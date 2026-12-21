# One-time setup (run with admin credentials): creates the public template bucket
# and publishes the current version's template. Releases then publish automatically
# via .github/workflows/bootstrap-template.yml.
set -euo pipefail

cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}

BUCKET=${BUCKET:-$($PY -c 'from thingflash.aws import bootstrap; print(bootstrap.TEMPLATE_BUCKET)')}
KEY=$($PY -c 'from thingflash.aws import bootstrap; print(bootstrap.TEMPLATE_KEY)')
REGION=${REGION:-us-east-1}
FILE=src/thingflash/aws/template/thingflash-bootstrap.yaml

# 1. The packaged file must be current.
if ! diff -q <($PY -m thingflash.aws.bootstrap) "$FILE" >/dev/null; then
  echo "error: $FILE is stale. Regenerate it first:" >&2
  echo "  $PY -m thingflash.aws.bootstrap > $FILE" >&2
  exit 1
fi

aws cloudformation validate-template --template-body "file://$FILE" --region "$REGION" >/dev/null
echo "✓ template is valid"

# 2. Create the bucket if it does not exist yet (bucket names are global: claim it early).
if ! aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
  if [ "$REGION" = "us-east-1" ]; then
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" >/dev/null
  else
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \
      --create-bucket-configuration "LocationConstraint=$REGION" >/dev/null
  fi
  echo "✓ created bucket $BUCKET"
fi

# 3. Allow public reads of bootstrap/* only (ACLs stay blocked; versioning keeps history).
aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
  "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=false,RestrictPublicBuckets=false"
aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
aws s3api put-bucket-policy --bucket "$BUCKET" --policy "$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [{
    "Sid": "PublicReadBootstrapTemplates",
    "Effect": "Allow",
    "Principal": "*",
    "Action": "s3:GetObject",
    "Resource": "arn:aws:s3:::$BUCKET/bootstrap/*"
  }]
}
JSON
)"

# 4. Upload and verify what the CLI will see.
aws s3 cp "$FILE" "s3://$BUCKET/$KEY" --content-type "text/yaml" --cache-control "max-age=300"
URL="https://$BUCKET.s3.amazonaws.com/$KEY"
if curl -fsS "$URL" | diff -q - "$FILE" >/dev/null; then
  echo "✓ published $URL"
else
  echo "error: $URL does not serve the expected file (account-level Block Public Access?)" >&2
  exit 1
fi
