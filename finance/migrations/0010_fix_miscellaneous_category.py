from django.db import migrations, models


def fix_spelling(apps, schema_editor):
    Transaction = apps.get_model("finance", "Transaction")
    Budget = apps.get_model("finance", "Budget")
    RecurringPayment = apps.get_model("finance", "RecurringPayment")
    PlannedTransaction = apps.get_model("finance", "PlannedTransaction")
    for model in (Transaction, Budget, RecurringPayment, PlannedTransaction):
        model.objects.filter(category="Miscellinious").update(category="Miscellaneous")


class Migration(migrations.Migration):
    dependencies = [
        ("finance", "0009_alter_budget_category_and_more"),
    ]

    operations = [
        migrations.RunPython(fix_spelling, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="transaction",
            name="category",
            field=models.CharField(
                choices=[
                    ("Food", "Food"),
                    ("Housing", "Housing"),
                    ("Transport", "Transport"),
                    ("Utilities", "Utilities"),
                    ("Health", "Health"),
                    ("Shopping", "Shopping"),
                    ("Entertainment", "Entertainment"),
                    ("Salary", "Salary"),
                    ("Miscellaneous", "Miscellaneous"),
                    ("Other", "Other"),
                ],
                max_length=20,
            ),
        ),
    ]
