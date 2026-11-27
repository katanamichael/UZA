import django.core.validators
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("finance", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="Account",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=50, unique=True)),
                ("kind", models.CharField(choices=[("cash", "Cash"), ("bank", "Bank account"), ("card", "Credit card"), ("other", "Other")], default="bank", max_length=8)),
                ("opening_balance", models.DecimalField(decimal_places=2, default=0, max_digits=12)),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.AddField(
            model_name="transaction",
            name="account",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="transactions", to="finance.account"),
        ),
        migrations.CreateModel(
            name="Transfer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("amount", models.DecimalField(decimal_places=2, max_digits=12, validators=[django.core.validators.MinValueValidator(0.01)])),
                ("date", models.DateField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("destination", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="transfers_in", to="finance.account")),
                ("source", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="transfers_out", to="finance.account")),
            ],
            options={"ordering": ["-date", "-created_at"]},
        ),
    ]
