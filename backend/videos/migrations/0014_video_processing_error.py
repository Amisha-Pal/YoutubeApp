from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("videos", "0013_video_width_height"),
    ]

    operations = [
        migrations.AddField(
            model_name="video",
            name="processing_error",
            field=models.CharField(blank=True, default="", max_length=300),
        ),
    ]
