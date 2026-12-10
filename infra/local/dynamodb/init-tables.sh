#!/usr/bin/env bash
set -eu

: "${AWS_ENDPOINT_URL:=http://dynamodb-local:8000}"
: "${AWS_REGION:=us-east-1}"
: "${AWS_DYNAMODB_TABLE:=solidarytech-volunteers}"

attempt=1
while ! aws dynamodb list-tables \
  --endpoint-url "$AWS_ENDPOINT_URL" \
  --region "$AWS_REGION" \
  >/dev/null 2>&1; do
  if [ "$attempt" -ge 30 ]; then
    echo "DynamoDB Local did not become ready after 60 seconds." >&2
    exit 1
  fi
  sleep 2
  attempt=$((attempt + 1))
done

if aws dynamodb describe-table \
  --table-name "$AWS_DYNAMODB_TABLE" \
  --endpoint-url "$AWS_ENDPOINT_URL" \
  --region "$AWS_REGION" \
  >/dev/null 2>&1; then
  echo "DynamoDB table already exists: $AWS_DYNAMODB_TABLE"
  exit 0
fi

aws dynamodb create-table \
  --table-name "$AWS_DYNAMODB_TABLE" \
  --attribute-definitions AttributeName=volunteer_id,AttributeType=S \
  --key-schema AttributeName=volunteer_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST \
  --endpoint-url "$AWS_ENDPOINT_URL" \
  --region "$AWS_REGION"

aws dynamodb wait table-exists \
  --table-name "$AWS_DYNAMODB_TABLE" \
  --endpoint-url "$AWS_ENDPOINT_URL" \
  --region "$AWS_REGION"
