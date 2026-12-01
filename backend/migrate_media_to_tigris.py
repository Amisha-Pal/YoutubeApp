
import os
import sys
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from dotenv import load_dotenv
from boto3.s3.transfer import TransferConfig
from botocore.config import Config

config=Config(
    signature_version="s3v4",
    s3={"addressing_style": "virtual"},
    connect_timeout=30,
    read_timeout=300,
    retries={
        "max_attempts": 10,
        "mode": "adaptive",
    },
),

# Load environment variables
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# Tigris configuration
ACCESS_KEY = os.getenv("AWS_ACCESS_KEY_ID")
SECRET_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
BUCKET_NAME = os.getenv("AWS_STORAGE_BUCKET_NAME", "youtube-media")
ENDPOINT_URL = os.getenv(
    "AWS_S3_ENDPOINT_URL",
    "https://t3.storage.dev",
)
REGION = os.getenv("AWS_S3_REGION_NAME", "auto")

MEDIA_ROOT = BASE_DIR / "media"

if not ACCESS_KEY or not SECRET_KEY:
    sys.exit("ERROR: Tigris credentials missing in .env")

if not MEDIA_ROOT.exists():
    sys.exit(f"ERROR: Media folder not found: {MEDIA_ROOT}")

# S3-compatible Tigris client
s3 = boto3.client(
    "s3",
    endpoint_url=ENDPOINT_URL,
    region_name=REGION,
    aws_access_key_id=ACCESS_KEY,
    aws_secret_access_key=SECRET_KEY,
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "virtual"},
    ),
)

files = [
    path for path in MEDIA_ROOT.rglob("*")
    if path.is_file()
]

print(f"\nFound {len(files)} files.")
print(f"Target bucket: {BUCKET_NAME}\n")

uploaded = []
failed = []

for index, file_path in enumerate(files, start=1):
    object_key = file_path.relative_to(MEDIA_ROOT).as_posix()

    try:
        # Skip existing objects only when their size matches.
        try:
            response = s3.head_object(
                Bucket=BUCKET_NAME,
                Key=object_key,
            )
            if response["ContentLength"] == file_path.stat().st_size:
                print(f"[{index}/{len(files)}] SKIPPED: {object_key}")
                uploaded.append(object_key)
                continue
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code not in ("404", "NoSuchKey", "NotFound"):
                raise

        transfer_config = TransferConfig(
            multipart_threshold=8 * 1024 * 1024,
            multipart_chunksize=16 * 1024 * 1024,
            max_concurrency=1,
            use_threads=False,
        )

        s3.upload_file(
            str(file_path),
            BUCKET_NAME,
            object_key,
            Config=transfer_config,
        )

        # Verify uploaded object size
        response = s3.head_object(
            Bucket=BUCKET_NAME,
            Key=object_key,
        )

        if response["ContentLength"] != file_path.stat().st_size:
            raise RuntimeError("Uploaded file size verification failed")

        print(f"[{index}/{len(files)}] UPLOADED: {object_key}")
        uploaded.append(object_key)

    except Exception as error:
        print(f"[{index}/{len(files)}] FAILED: {object_key}")
        print(f"    Reason: {error}")
        failed.append(object_key)

print("\n" + "=" * 55)
print("MIGRATION SUMMARY")
print("=" * 55)
print(f"Total files : {len(files)}")
print(f"Successful  : {len(uploaded)}")
print(f"Failed      : {len(failed)}")

if failed:
    print("\nFailed files:")
    for key in failed:
        print(f" - {key}")

    sys.exit(1)

print("\nAll files uploaded and verified successfully.")
print("Original local files have NOT been deleted.")

