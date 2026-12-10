from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('user', '0148_verify_existing_archive_public_rfq'),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='pragmadinarrechargerequest',
            constraint=models.UniqueConstraint(
                condition=models.Q(('status', 'pending')),
                fields=('supplier',),
                name='uniq_pending_recharge_per_supplier',
            ),
        ),
    ]
