from django.db import migrations

# Frozen here: a migration must not change when user.rbac does.
ROLES = ('ULTRA_ADMIN', 'ADMIN_GENERAL', 'ADMIN_SUPPORT')
CODES = ('communications.reply', 'communications.manage')


def grant(apps, schema_editor):
    """Append only, so other changes made to these roles are kept."""
    PlatformRole = apps.get_model('user', 'PlatformRole')
    for role in PlatformRole.objects.filter(code__in=ROLES):
        current = list(role.permissions or [])
        missing = [code for code in CODES if code not in current]
        if missing:
            role.permissions = current + missing
            role.save(update_fields=['permissions'])


def revoke(apps, schema_editor):
    PlatformRole = apps.get_model('user', 'PlatformRole')
    for role in PlatformRole.objects.filter(code__in=ROLES):
        role.permissions = [code for code in role.permissions or [] if code not in CODES]
        role.save(update_fields=['permissions'])


class Migration(migrations.Migration):

    dependencies = [('communication_hub', '0003_internal_note_and_sources')]

    operations = [migrations.RunPython(grant, revoke)]
