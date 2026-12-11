from django.db import migrations

# Frozen here: a migration must not change when user.rbac does.
GRANTS = {
    'ULTRA_ADMIN': ['communications.read', 'communications.read_private'],
    'ADMIN_GENERAL': ['communications.read'],
    'ADMIN_SUPPORT': ['communications.read'],
}


def grant(apps, schema_editor):
    """Append only, so other changes made to these roles are kept."""
    PlatformRole = apps.get_model('user', 'PlatformRole')
    for role in PlatformRole.objects.filter(code__in=GRANTS):
        current = list(role.permissions or [])
        missing = [code for code in GRANTS[role.code] if code not in current]
        if missing:
            role.permissions = current + missing
            role.save(update_fields=['permissions'])


def revoke(apps, schema_editor):
    PlatformRole = apps.get_model('user', 'PlatformRole')
    for role in PlatformRole.objects.filter(code__in=GRANTS):
        role.permissions = [
            code for code in role.permissions or [] if code not in GRANTS[role.code]
        ]
        role.save(update_fields=['permissions'])


class Migration(migrations.Migration):

    dependencies = [
        ('communication_hub', '0001_initial'),
        ('user', '0150_pakmedia_message_kind'),
    ]

    operations = [migrations.RunPython(grant, revoke)]
