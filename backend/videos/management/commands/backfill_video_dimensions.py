"""Fill in width/height for videos processed before they were recorded, so Shorts can be detected."""

from django.core.management.base import BaseCommand

from videos.models import SHORT_MAX_DURATION, Video
from videos.storage_utils import local_media_file
from videos.tasks import probe_display_size


class Command(BaseCommand):
    help = (
        "Probe the original file of each video with no recorded size and report its width/height. "
        "Only reads media files. Writes nothing unless --apply is given, and then only width/height."
    )

    def add_arguments(self, parser):
        parser.add_argument("ids", nargs="*", type=int, help="Video IDs (default: all without a size)")
        parser.add_argument("--apply", action="store_true", help="Save the probed width/height")

    def handle(self, *args, **options):
        videos = Video.objects.order_by("id")
        if options["ids"]:
            videos = videos.filter(id__in=options["ids"])
        else:
            videos = videos.filter(width=0)

        updated = 0
        for video in videos:
            if not video.video_file or not video.video_file.storage.exists(video.video_file.name):
                self.stdout.write(f"#{video.id}: original file missing, skipped")
                continue
            try:
                with local_media_file(video.video_file) as path:
                    width, height = probe_display_size(path)
            except Exception as error:
                self.stdout.write(f"#{video.id}: could not probe ({error}), skipped")
                continue

            short = 0 < video.duration <= SHORT_MAX_DURATION and 0 < width <= height
            self.stdout.write(
                f"#{video.id}: {width}x{height}, {video.duration}s"
                f"{' -> Short' if short else ''}"
            )
            if options["apply"]:
                # update() leaves updated_at and every other column untouched.
                Video.objects.filter(pk=video.pk).update(width=width, height=height)
                updated += 1

        if options["apply"]:
            self.stdout.write(self.style.SUCCESS(f"Updated {updated} video(s)."))
        else:
            self.stdout.write("Dry run: nothing saved. Re-run with --apply to save.")
