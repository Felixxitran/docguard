#!/usr/bin/env bash
# Crée le bucket S3 et les files SQS dans la région canadienne, avec les protections de base.
# Usage : AWS_PROFILE=monprofil ./infra/aws_bootstrap.sh docguard-docs-<un-suffixe-unique>
# (L'étape 5 remplacera ce script par du Terraform.)
set -euo pipefail
BUCKET="${1:?nom du bucket (unique mondialement)}"
REGION="ca-central-1"

aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \
  --create-bucket-configuration LocationConstraint="$REGION"
aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
aws s3api put-bucket-encryption --bucket "$BUCKET" --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"},"BucketKeyEnabled":true}]}'
# Refuse tout accès non chiffré en transit (HTTP)
aws s3api put-bucket-policy --bucket "$BUCKET" --policy "{
  \"Version\":\"2012-10-17\",\"Statement\":[{
    \"Sid\":\"DenyInsecureTransport\",\"Effect\":\"Deny\",\"Principal\":\"*\",\"Action\":\"s3:*\",
    \"Resource\":[\"arn:aws:s3:::$BUCKET\",\"arn:aws:s3:::$BUCKET/*\"],
    \"Condition\":{\"Bool\":{\"aws:SecureTransport\":\"false\"}}}]}"

aws sqs create-queue --region "$REGION" --queue-name docguard-extract-dlq >/dev/null
DLQ_URL=$(aws sqs get-queue-url --region "$REGION" --queue-name docguard-extract-dlq --query QueueUrl --output text)
DLQ_ARN=$(aws sqs get-queue-attributes --region "$REGION" --queue-url "$DLQ_URL" \
  --attribute-names QueueArn --query Attributes.QueueArn --output text)
aws sqs create-queue --region "$REGION" --queue-name docguard-extract --attributes \
  "{\"VisibilityTimeout\":\"120\",\"SqsManagedSseEnabled\":\"true\",\"RedrivePolicy\":\"{\\\"deadLetterTargetArn\\\":\\\"$DLQ_ARN\\\",\\\"maxReceiveCount\\\":\\\"5\\\"}\"}" >/dev/null
aws sqs set-queue-attributes --region "$REGION" --queue-url "$DLQ_URL" --attributes SqsManagedSseEnabled=true

echo "Bucket : $BUCKET"
echo "Queue  : $(aws sqs get-queue-url --region "$REGION" --queue-name docguard-extract --query QueueUrl --output text)"
