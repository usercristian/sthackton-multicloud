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
  EXISTING_KEY_COUNT=$(aws dynamodb describe-table \
    --table-name "$AWS_DYNAMODB_TABLE" \
    --endpoint-url "$AWS_ENDPOINT_URL" \
    --region "$AWS_REGION" \
    --query 'length(Table.KeySchema)' \
    --output text)
  EXISTING_HASH_KEY=$(aws dynamodb describe-table \
    --table-name "$AWS_DYNAMODB_TABLE" \
    --endpoint-url "$AWS_ENDPOINT_URL" \
    --region "$AWS_REGION" \
    --query 'Table.KeySchema[0].AttributeName' \
    --output text)
  EXISTING_HASH_TYPE=$(aws dynamodb describe-table \
    --table-name "$AWS_DYNAMODB_TABLE" \
    --endpoint-url "$AWS_ENDPOINT_URL" \
    --region "$AWS_REGION" \
    --query 'Table.AttributeDefinitions[?AttributeName==`id`].AttributeType | [0]' \
    --output text)
  if [ "$EXISTING_KEY_COUNT" != "1" ] ||
     [ "$EXISTING_HASH_KEY" != "id" ] ||
     [ "$EXISTING_HASH_TYPE" != "S" ]; then
    echo "DynamoDB table $AWS_DYNAMODB_TABLE has an incompatible primary key; migrate it before restarting local services." >&2
    exit 1
  fi
  echo "DynamoDB table already exists with the expected schema: $AWS_DYNAMODB_TABLE"
  exit 0
fi

aws dynamodb create-table \
  --table-name "$AWS_DYNAMODB_TABLE" \
  --attribute-definitions AttributeName=id,AttributeType=S \
  --key-schema AttributeName=id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST \
  --endpoint-url "$AWS_ENDPOINT_URL" \
  --region "$AWS_REGION"

aws dynamodb wait table-exists \
  --table-name "$AWS_DYNAMODB_TABLE" \
  --endpoint-url "$AWS_ENDPOINT_URL" \
  --region "$AWS_REGION"
