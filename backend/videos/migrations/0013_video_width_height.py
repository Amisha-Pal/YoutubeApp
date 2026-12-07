from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("videos", "0012_alter_notification_notification_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="video",
            name="width",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="video",
            name="height",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
