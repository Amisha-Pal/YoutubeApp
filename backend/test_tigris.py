import os
import boto3
from dotenv import load_dotenv
from botocore.config import Config

load_dotenv(".env")

client = boto3.client(
    "s3",
    endpoint_url=os.getenv("AWS_S3_ENDPOINT_URL"),
    aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
    region_name=os.getenv("AWS_S3_REGION_NAME", "auto"),
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "virtual"},
    ),
)

bucket = os.getenv("AWS_STORAGE_BUCKET_NAME")
key = "test/youtubeapp-test.txt"

try:
    client.put_object(
        Bucket=bucket,
        Key=key,
        Body=b"Tigris upload test successful!",
        ContentType="text/plain",
    )
    print("1. UPLOAD SUCCESS")

    response = client.get_object(Bucket=bucket, Key=key)
    content = response["Body"].read().decode("utf-8")
    print("2. READ SUCCESS:", content)
    client.delete_object(Bucket=bucket, Key=key)
    print("3. DELETE SUCCESS")

except Exception as error:
    print("TEST FAILED:", type(error).__name__, str(error))
