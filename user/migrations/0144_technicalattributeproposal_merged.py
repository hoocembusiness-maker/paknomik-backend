from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('user', '0143_campaign_vitrine_search_formats'),
    ]

    operations = [
        migrations.AddField(
            model_name='technicalattributeproposal',
            name='merged_into',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='merged_proposals',
                to='user.technicalattribute',
            ),
        ),
        migrations.AlterField(
            model_name='technicalattributeproposal',
            name='status',
            field=models.CharField(
                choices=[
                    ('pending', 'En attente'),
                    ('generalized', 'Généralisé'),
                    ('rejected', 'Refusé'),
                    ('merged', 'Fusionné'),
                ],
                db_index=True,
                default='pending',
                max_length=16,
            ),
        ),
    ]
