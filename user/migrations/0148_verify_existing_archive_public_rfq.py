"""Data migration.

1. Existing users are marked email_verified=True.
2. Public RFQ demands are ARCHIVED (closed and removed from the market). The tables are
   shared with private quote requests, so nothing is dropped.
3. Duplicate pending recharge requests are rejected (newest kept) so that the unique
   constraint of the next migration can be created.

DATA BACKUP: take a database backup before applying; the reverse operation does not
restore the previous values.
"""

from django.db import migrations
from django.utils import timezone


def forwards(apps, schema_editor):
    User = apps.get_model('user', 'User')
    QuoteDemand = apps.get_model('user', 'QuoteDemand')
    Recharge = apps.get_model('user', 'PragmadinarRechargeRequest')

    User.objects.update(email_verified=True)

    public = QuoteDemand.objects.filter(kind='public')
    public.filter(status='open').update(status='closed')
    public.update(visible_on_market=False, admin_queue=False)

    seen = set()
    for row in Recharge.objects.filter(status='pending').order_by('-created_at', '-id'):
        if row.supplier_id in seen:
            row.status = 'rejected'
            row.reviewed_at = timezone.now()
            row.save(update_fields=['status', 'reviewed_at'])
        seen.add(row.supplier_id)


class Migration(migrations.Migration):

    dependencies = [
        ('user', '0147_email_verification_pakmedia'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
