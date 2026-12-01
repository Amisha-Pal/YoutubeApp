"""Read-only report of which media files each video record can actually reach."""

import json
import os

from django.conf import settings
from django.core.management.base import BaseCommand

from videos.models import Video
from videos.storage_utils import storage_name_from_reference


class Command(BaseCommand):
    help = "Report missing originals, thumbnails and quality files per video. Changes nothing."

    def add_arguments(self, parser):
        parser.add_argument("ids", nargs="*", type=int, help="Video IDs (default: all)")
        parser.add_argument("--json", action="store_true", help="Print JSON instead of text")

    def handle(self, *args, **options):
        videos = Video.objects.select_related("owner").order_by("id")
        if options["ids"]:
            videos = videos.filter(id__in=options["ids"])

        report = [self.audit(video) for video in videos]

        if options["json"]:
            self.stdout.write(json.dumps(report, indent=2, default=str))
            return

        for row in report:
            self.stdout.write(
                f"#{row['id']} {row['title']!r} owner={row['owner']} "
                f"status={row['status']} visibility={row['visibility']} created={row['created_at']}"
            )
            for kind in ("original", "thumbnail"):
                self.stdout.write(f"  {kind}: {self.describe(row[kind])}")
            for label, entry in row["qualities"].items():
                self.stdout.write(f"  {label}: {self.describe(entry)}")
        missing = sum(1 for row in report if not row["original"]["in_storage"])
        self.stdout.write(f"{len(report)} videos checked, {missing} without a reachable original.")

    @staticmethod
    def describe(entry):
        if not entry["name"]:
            return "none recorded"
        where = []
        if entry["in_storage"]:
            where.append("storage")
        if entry["on_local_disk"]:
            where.append("local MEDIA_ROOT")
        return f"{entry['name']} -> {', '.join(where) or 'MISSING'}"

    def check_file(self, storage, name):
        entry = {"name": name, "in_storage": False, "on_local_disk": False}
        if not name:
            return entry
        try:
            entry["in_storage"] = storage.exists(name)
        except Exception as error:  # noqa: BLE001 - report, never crash an audit
            entry["error"] = type(error).__name__
        entry["on_local_disk"] = os.path.isfile(os.path.join(settings.MEDIA_ROOT, name))
        return entry

    def audit(self, video):
        storage = video.video_file.storage
        return {
            "id": video.id,
            "title": video.title,
            "owner": video.owner.username,
            "status": video.status,
            "visibility": video.visibility,
            "created_at": video.created_at,
            "original": self.check_file(storage, video.video_file.name or ""),
            "thumbnail": self.check_file(video.thumbnail.storage, video.thumbnail.name or ""),
            "qualities": {
                label: self.check_file(storage, storage_name_from_reference(reference) or "")
                for label, reference in (video.video_qualities or {}).items()
            },
        }
