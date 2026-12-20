#!/bin/bash
# Exécuté par LocalStack une fois prêt : bucket + file principale + file des échecs (DLQ).
set -euo pipefail
awslocal s3 mb s3://docguard-docs-dev --region ca-central-1
awslocal sqs create-queue --queue-name docguard-extract-dlq --region ca-central-1
DLQ_ARN=$(awslocal sqs get-queue-attributes --region ca-central-1 \
  --queue-url http://localhost:4566/000000000000/docguard-extract-dlq \
  --attribute-names QueueArn --query 'Attributes.QueueArn' --output text)
awslocal sqs create-queue --queue-name docguard-extract --region ca-central-1 --attributes \
  "{\"VisibilityTimeout\":\"120\",\"RedrivePolicy\":\"{\\\"deadLetterTargetArn\\\":\\\"${DLQ_ARN}\\\",\\\"maxReceiveCount\\\":\\\"5\\\"}\"}"
