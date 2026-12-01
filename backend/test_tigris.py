"""Tigris/S3 upload-read-delete round trip, run against a moto mock only.

Never talks to the real Tigris bucket: moto intercepts every boto3 call and the
credentials/bucket below are fake. Runs with `manage.py test` or `python -m unittest test_tigris`.
"""
import os
import unittest
from unittest import mock

import boto3
from botocore.config import Config
from moto import mock_aws

FAKE_ENV = {
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",
    "AWS_SESSION_TOKEN": "testing",
    "AWS_DEFAULT_REGION": "us-east-1",
}


@mock_aws
class TigrisUploadReadDeleteTests(unittest.TestCase):
    bucket = "youtube-media-test"
    key = "test/youtubeapp-test.txt"

    def setUp(self):
        env = mock.patch.dict(os.environ, FAKE_ENV)
        env.start()
        self.addCleanup(env.stop)
        self.client = boto3.client(
            "s3",
            region_name="us-east-1",
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "virtual"},
            ),
        )
        self.client.create_bucket(Bucket=self.bucket)

    def test_upload_read_delete(self):
        self.client.put_object(
            Bucket=self.bucket,
            Key=self.key,
            Body=b"Tigris upload test successful!",
            ContentType="text/plain",
        )

        response = self.client.get_object(Bucket=self.bucket, Key=self.key)
        self.assertEqual(response["Body"].read(), b"Tigris upload test successful!")
        self.assertEqual(response["ContentType"], "text/plain")

        self.client.delete_object(Bucket=self.bucket, Key=self.key)
        listing = self.client.list_objects_v2(Bucket=self.bucket)
        self.assertEqual(listing.get("KeyCount", 0), 0)


if __name__ == "__main__":
    unittest.main()
