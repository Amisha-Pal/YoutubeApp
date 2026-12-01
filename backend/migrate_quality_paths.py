import os
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from videos.models import Video

videos = Video.objects.filter(status="published")

updated = 0

for video in videos:
    qualities = video.video_qualities or {}
    changed = False

    for quality, path in qualities.items():
        if isinstance(path, str) and path.startswith("/media/"):
            new_path = path.removeprefix("/media/")

            qualities[quality] = new_path
            changed = True

            print(f"Video ID: {video.id}")
            print(f"  {quality}: {path}")
            print(f"  NEW:     {new_path}")

    if changed:
        video.video_qualities = qualities
        video.save(update_fields=["video_qualities"])
        updated += 1

print("\nMigration completed!")
print(f"Videos updated: {updated}")
