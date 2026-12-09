"""Compare what Django thinks is migrated against what the database has.

Needed when `migrate` fails with "relation ... already exists": that means
the TABLE is there but django_migrations has no row saying so, and the two
have to be reconciled by hand. The dangerous half of that job is deciding
which migrations to --fake, because faking one whose columns are NOT
actually present leaves the schema permanently out of step with the code.

Read-only. It changes nothing; it prints the commands to run.

    python manage.py migration_doctor
    python manage.py migration_doctor --app geo
"""
from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


class Command(BaseCommand):
    help = "Diagnose unapplied migrations against the real schema."

    def add_arguments(self, parser):
        parser.add_argument("--app", help="Limit to one app label.")


    @staticmethod
    def _table_for(app_label, model_name, options):
        """The real table name for a model in a migration.

        Deriving it from the model name is wrong whenever Meta.db_table is
        set -- which it is throughout this project, because the schema came
        from Laravel ("expansion_requests", not "geo_expansionrequest").
        Asking the app registry is the only reliable route; the migration's
        own options are the fallback for models the code no longer has.
        """
        from django.apps import apps as django_apps
        try:
            return django_apps.get_model(app_label, model_name)._meta.db_table
        except LookupError:
            pass
        explicit = (options or {}).get("db_table")
        return explicit or "%s_%s" % (app_label, model_name.lower())

    def handle(self, *args, **opts):
        executor = MigrationExecutor(connection)
        targets = executor.loader.graph.leaf_nodes()
        plan = executor.migration_plan(targets)

        existing_tables = set(connection.introspection.table_names())

        def columns(table):
            if table not in existing_tables:
                return set()
            with connection.cursor() as cursor:
                return {c.name for c in
                        connection.introspection.get_table_description(
                            cursor, table)}

        self.stdout.write(self.style.MIGRATE_HEADING("DATABASE"))
        self.stdout.write("  engine : %s"
                          % connection.settings_dict["ENGINE"].split(".")[-1])
        self.stdout.write("  name   : %s" % connection.settings_dict["NAME"])
        self.stdout.write("  tables : %d" % len(existing_tables))

        if not plan:
            self.stdout.write(self.style.SUCCESS(
                "\nNothing to apply -- the database is up to date."))
            return

        self.stdout.write(self.style.MIGRATE_HEADING("\nUNAPPLIED MIGRATIONS"))
        fake_safe, real = [], []

        for migration, _backwards in plan:
            if opts["app"] and migration.app_label != opts["app"]:
                continue
            label = "%s.%s" % (migration.app_label, migration.name)

            creates, adds = [], []
            for op in migration.operations:
                name = op.__class__.__name__
                if name == "CreateModel":
                    creates.append(op)
                elif name == "AddField":
                    adds.append(op)

            notes, present, missing = [], 0, 0
            for op in creates:
                table = self._table_for(migration.app_label, op.name,
                                        op.options)
                if table in existing_tables:
                    present += 1
                    notes.append("table %s ALREADY EXISTS" % table)
                else:
                    missing += 1
                    notes.append("table %s is missing" % table)

            for op in adds:
                table = self._table_for(migration.app_label, op.model_name,
                                        None)
                if table not in existing_tables:
                    notes.append("table %s is missing, so %s cannot be "
                                 "checked" % (table, op.name))
                    missing += 1
                    continue
                # The column is named after the field, except for a FK,
                # where Django appends _id unless db_column overrides it.
                column = getattr(op.field, "db_column", None) or op.name
                if getattr(op.field, "remote_field", None) and \
                        not getattr(op.field, "db_column", None):
                    column = op.name + "_id"
                if column in columns(table):
                    present += 1
                    notes.append("%s.%s ALREADY EXISTS" % (table, column))
                else:
                    missing += 1
                    notes.append("%s.%s is missing" % (table, column))

            if present and not missing:
                verdict, style = "ALREADY IN THE DATABASE -> --fake", \
                    self.style.WARNING
                fake_safe.append(label)
            elif present and missing:
                verdict, style = "PARTIALLY APPLIED -> DO NOT FAKE", \
                    self.style.ERROR
                real.append(label)
            else:
                verdict, style = "not applied -> apply normally", \
                    self.style.SUCCESS
                real.append(label)

            self.stdout.write("\n  %s" % label)
            self.stdout.write("    %s" % style(verdict))
            for note in notes[:6]:
                self.stdout.write("      - %s" % note)

        self.stdout.write(self.style.MIGRATE_HEADING("\nWHAT TO RUN"))
        if fake_safe:
            self.stdout.write(
                "  These already exist in the database. Record them as\n"
                "  applied WITHOUT touching the schema, one at a time:")
            for label in fake_safe:
                app, name = label.split(".", 1)
                self.stdout.write("      python manage.py migrate %s %s --fake"
                                  % (app, name))
        if real:
            self.stdout.write(
                "\n  Then apply the rest for real:\n"
                "      python manage.py migrate")
        self.stdout.write(self.style.WARNING(
            "\n  Back the database up first. --fake rewrites history without\n"
            "  checking, so a wrong call here is not self-correcting."))
