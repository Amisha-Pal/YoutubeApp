"""Re-queue videos left in "processing", e.g. after a restart or a lost Redis message."""

from django.core.management.base import BaseCommand

from videos.models import Video
from videos.tasks import compress_uploaded_video


class Command(BaseCommand):
    help = (
        "Queue compress_uploaded_video for every video still processing. "
        "Safe to repeat: a run that finds the work done only finishes or skips it. "
        "Run it before the web server starts, so no upload is still being staged."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="List the videos without queueing them")

    def handle(self, *args, **options):
        ids = list(
            Video.objects.filter(status=Video.Status.PROCESSING)
            .order_by("created_at")
            .values_list("id", flat=True)
        )
        if not ids:
            self.stdout.write("No videos are waiting for processing.")
            return

        if options["dry_run"]:
            self.stdout.write(f"Would queue {len(ids)} video(s): {', '.join(map(str, ids))}")
            return

        for video_id in ids:
            compress_uploaded_video.delay(video_id)
        self.stdout.write(f"Queued {len(ids)} video(s): {', '.join(map(str, ids))}")
