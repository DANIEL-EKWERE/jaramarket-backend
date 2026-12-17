from django.db import models
from api.base import SoftDeleteModel, TimestampedModel


class CategoryType(TimestampedModel):
    name = models.CharField(max_length=255)

    class Meta:
        db_table = "category_types"

    def __str__(self):
        return self.name


class Category(SoftDeleteModel):
    name = models.CharField(max_length=255)
    category_type = models.ForeignKey(CategoryType, on_delete=models.CASCADE, db_column="category_type_id",
                                      default=1, db_constraint=False, related_name="categories")
    description = models.TextField(null=True, blank=True)
    sort_by = models.IntegerField(default=100)
    users = models.ManyToManyField("accounts.User", through="CategoryUser", related_name="categories")

    class Meta:
        db_table = "categories"

    def __str__(self):
        return self.name


class CategoryUser(TimestampedModel):
    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE, db_column="user_id")
    category = models.ForeignKey(Category, on_delete=models.CASCADE, db_column="category_id")

    class Meta:
        db_table = "category_user"

    def __str__(self):
        return f"{self.user} — {self.category}"


class Product(TimestampedModel):
    name = models.CharField(max_length=255)
    description = models.TextField(null=True, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    discount_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    stock = models.IntegerField(default=0)
    preparation_steps = models.TextField(null=True, blank=True)
    rating = models.FloatField(null=True, blank=True)
    image_url = models.CharField(max_length=255, null=True, blank=True)
    # Recipe walkthrough on YouTube, surfaced as the app's "Watch Video"
    # button. Stored as the raw link the admin pastes; the app normalises it
    # to a watch URL so any share/short/embed form works.
    youtube_url = models.CharField(max_length=500, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    categories = models.ManyToManyField(Category, through="CategoryProduct", related_name="products")

    class Meta:
        db_table = "products"

    def __str__(self):
        return self.name

    def get_price_for_location(self, state_id=None):
        if state_id:
            sp = self.state_prices.filter(state_id=state_id).first()
            if sp:
                return {"price": sp.price, "discount_price": sp.discount_price, "price_source": "state"}
        return {"price": self.price, "discount_price": self.discount_price, "price_source": "default"}

    def is_suspended_in(self, state_id=None, lga_id=None, market_id=None):
        if state_id and self.state_suspensions.filter(state_id=state_id).exists():
            return True
        if lga_id and self.lga_suspensions.filter(lga_id=lga_id).exists():
            return True
        if market_id and self.market_suspensions.filter(market_id=market_id).exists():
            return True
        return False


class CategoryProduct(TimestampedModel):
    category = models.ForeignKey(Category, on_delete=models.CASCADE, db_column="category_id")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, db_column="product_id")

    class Meta:
        db_table = "category_product"

    def __str__(self):
        return f"{self.product} — {self.category}"


class Step(TimestampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, db_column="product_id", related_name="steps")
    description = models.TextField()

    class Meta:
        db_table = "steps"

    def __str__(self):
        return f"{self.product}: {self.description[:40]}"


class Uom(TimestampedModel):
    code = models.CharField(max_length=255)
    name = models.CharField(max_length=255)

    class Meta:
        db_table = "uoms"

    def __str__(self):
        return self.name


class Ingredient(TimestampedModel):
    category = models.ForeignKey(Category, on_delete=models.CASCADE, null=True, blank=True,
                                 db_column="category_id", db_constraint=False, related_name="ingredients")
    name = models.CharField(max_length=255)
    description = models.TextField(null=True, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    discounted_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=20)
    stock = models.IntegerField(default=0)
    image_url = models.CharField(max_length=255, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    products = models.ManyToManyField(Product, through="IngredientProduct", related_name="ingredients")

    class Meta:
        db_table = "ingredients"

    def __str__(self):
        return self.name

    @property
    def uom(self):
        return Uom.objects.filter(code=self.unit).first()

    def get_price_for_location(self, lga_id=None, state_id=None):
        if lga_id:
            lp = self.lga_prices.filter(lga_id=lga_id).first()
            if lp:
                return {"price": lp.price, "discounted_price": lp.discounted_price, "price_source": "lga"}
        if state_id:
            sp = self.state_prices.filter(state_id=state_id).first()
            if sp:
                return {"price": sp.price, "discounted_price": sp.discounted_price, "price_source": "state"}
        return {"price": self.price, "discounted_price": self.discounted_price, "price_source": "default"}

    def is_suspended_in(self, state_id=None, lga_id=None, market_id=None):
        if state_id and self.state_suspensions.filter(state_id=state_id).exists():
            return True
        if lga_id and self.lga_suspensions.filter(lga_id=lga_id).exists():
            return True
        if market_id and self.market_suspensions.filter(market_id=market_id).exists():
            return True
        return False


class IngredientProduct(TimestampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, db_column="product_id")
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE, db_column="ingredient_id")
    quantity = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=255, null=True, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        db_table = "ingredient_product"

    def __str__(self):
        amount = f" x{self.quantity}{self.unit or ''}" if self.quantity else ""
        return f"{self.product} — {self.ingredient}{amount}"


class ProductStatePrice(TimestampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, db_column="product_id", related_name="state_prices")
    state = models.ForeignKey("geo.State", on_delete=models.CASCADE, db_column="state_id")
    price = models.DecimalField(max_digits=10, decimal_places=2)
    discount_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        db_table = "product_state_prices"
        unique_together = (("product", "state"),)

    def __str__(self):
        return f"{self.product} in {self.state}: {self.price}"


class IngredientStatePrice(TimestampedModel):
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE, db_column="ingredient_id", related_name="state_prices")
    state = models.ForeignKey("geo.State", on_delete=models.CASCADE, db_column="state_id")
    price = models.DecimalField(max_digits=10, decimal_places=2)
    discounted_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        db_table = "ingredient_state_prices"
        unique_together = (("ingredient", "state"),)

    def __str__(self):
        return f"{self.ingredient} in {self.state}: {self.price}"


class IngredientLgaPrice(TimestampedModel):
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE, db_column="ingredient_id", related_name="lga_prices")
    lga = models.ForeignKey("geo.Lga", on_delete=models.CASCADE, db_column="lga_id")
    price = models.DecimalField(max_digits=10, decimal_places=2)
    discounted_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        db_table = "ingredient_lga_prices"
        unique_together = (("ingredient", "lga"),)

    def __str__(self):
        return f"{self.ingredient} in {self.lga}: {self.price}"


# ── Location-scoped suspension ──────────────────────────────────────────────
# A product/ingredient stays globally active (is_active=True) but can be
# blocked from showing up in specific states/LGAs -- row existence means
# "suspended here". Admin's previous only option was the global is_active
# toggle, which suspended an item everywhere at once.

class ProductStateSuspension(TimestampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, db_column="product_id", related_name="state_suspensions")
    state = models.ForeignKey("geo.State", on_delete=models.CASCADE, db_column="state_id")

    class Meta:
        db_table = "product_state_suspensions"
        unique_together = (("product", "state"),)

    def __str__(self):
        return f"{self.product} suspended in {self.state}"


class ProductLgaSuspension(TimestampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, db_column="product_id", related_name="lga_suspensions")
    lga = models.ForeignKey("geo.Lga", on_delete=models.CASCADE, db_column="lga_id")

    class Meta:
        db_table = "product_lga_suspensions"
        unique_together = (("product", "lga"),)

    def __str__(self):
        return f"{self.product} suspended in {self.lga}"


class IngredientStateSuspension(TimestampedModel):
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE, db_column="ingredient_id", related_name="state_suspensions")
    state = models.ForeignKey("geo.State", on_delete=models.CASCADE, db_column="state_id")

    class Meta:
        db_table = "ingredient_state_suspensions"
        unique_together = (("ingredient", "state"),)

    def __str__(self):
        return f"{self.ingredient} suspended in {self.state}"


class IngredientLgaSuspension(TimestampedModel):
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE, db_column="ingredient_id", related_name="lga_suspensions")
    lga = models.ForeignKey("geo.Lga", on_delete=models.CASCADE, db_column="lga_id")

    class Meta:
        db_table = "ingredient_lga_suspensions"
        unique_together = (("ingredient", "lga"),)

    def __str__(self):
        return f"{self.ingredient} suspended in {self.lga}"


class ProductMarketSuspension(TimestampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, db_column="product_id", related_name="market_suspensions")
    market = models.ForeignKey("vendors.Market", on_delete=models.CASCADE, db_column="market_id")

    class Meta:
        db_table = "product_market_suspensions"
        unique_together = (("product", "market"),)

    def __str__(self):
        return f"{self.product} suspended at {self.market}"


class IngredientMarketSuspension(TimestampedModel):
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE, db_column="ingredient_id", related_name="market_suspensions")
    market = models.ForeignKey("vendors.Market", on_delete=models.CASCADE, db_column="market_id")

    class Meta:
        db_table = "ingredient_market_suspensions"
        unique_together = (("ingredient", "market"),)

    def __str__(self):
        return f"{self.ingredient} suspended at {self.market}"



class FoodRequest(TimestampedModel):
    """A food customers searched for and couldn't find, and asked us to add.

    One row per food (matched on a normalised name), counting requests and
    distinct people separately -- like the expansion watchlist, so one
    persistent customer can't look like a crowd.
    """
    NEW, PLANNED, ADDED, DECLINED = "new", "planned", "added", "declined"
    STATUS_CHOICES = [(NEW, "New"), (PLANNED, "Planned"), (ADDED, "Added"),
                      (DECLINED, "Declined")]

    name = models.CharField(max_length=120)
    normalized_name = models.CharField(max_length=120, unique=True)
    request_count = models.PositiveIntegerField(default=0)
    unique_users = models.PositiveIntegerField(default=0)
    last_requested_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=NEW)

    class Meta:
        db_table = "food_requests"
        ordering = ["-unique_users", "-request_count"]

    def __str__(self):
        return f"{self.name} ({self.unique_users} people)"


class FoodRequestUser(TimestampedModel):
    """Who asked, so the people count is real."""
    food_request = models.ForeignKey(FoodRequest, on_delete=models.CASCADE,
                                     db_column="food_request_id", related_name="requesters")
    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE, db_column="user_id")

    class Meta:
        db_table = "food_request_users"
        unique_together = (("food_request", "user"),)
