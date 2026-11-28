# Serverless REST API with Cognito Authentication, DynamoDB & WAF

A serverless To-Do REST API on AWS. Users sign in with **Amazon Cognito**, call the API through **API Gateway**, business logic runs in **AWS Lambda**, data is stored in **Amazon DynamoDB**, the API is protected by **AWS WAF**, and every request is traced end to end with **AWS X-Ray**.

- **Region:** `eu-north-1` (Stockholm)
- **Compute model:** fully serverless, no server to manage
- **Multi-tenancy:** every user can only read and write their own tasks

## Table of contents

1. [Architecture](#1-architecture)
2. [AWS services](#2-aws-services)
3. [Data model](#3-data-model-dynamodb)
4. [API reference](#4-api-reference)
5. [Security](#5-security)
6. [Observability](#6-observability)
7. [Deployment instructions](#7-deployment-instructions)
8. [Testing instructions](#8-testing-instructions)
9. [Cost and cleanup](#9-cost-and-cleanup)
10. [Limitations](#10-limitations)
11. [What I learned](#11-what-i-learned)
12. [Repository structure](#12-repository-structure)

---

## 1. Architecture

![Architecture diagram](docs/architecture.png)

*Editable source: [`docs/architecture.drawio`](docs/architecture.drawio).*

**Request flow**

1. The client signs in to **Cognito** and receives JWT tokens.
2. The client calls the API and sends the **ID token** in the `Authorization` header.
3. **AWS WAF** inspects the request: SQL injection rules, OWASP common rules and a per-IP rate limit.
4. **API Gateway** validates the JWT with the **Cognito authorizer**. Invalid or missing tokens are rejected before reaching Lambda.
5. **Lambda** (`TodosHandler`) runs the CRUD logic. The user identity comes from the verified token claim `sub`.
6. **DynamoDB** stores the tasks, partitioned by `userId`.
7. **X-Ray** traces API Gateway and Lambda, and **CloudWatch** collects the logs.

---

## 2. AWS services

| Service | Role in this project |
|---|---|
| **Amazon Cognito** | User Pool (Essentials tier), app client `TodosApp`, JWT tokens |
| **API Gateway (REST)** | API `TodosAPI`, stage `prod`, Cognito authorizer `CognitoAuth`, Lambda proxy integration |
| **AWS Lambda** | Function `TodosHandler` (Python 3.12, 128 MB, 3 s timeout) |
| **Amazon DynamoDB** | Table `Todos`, on-demand capacity, one Global Secondary Index |
| **AWS WAF** | Web ACL `todos-waf`: SQLi rule set, Common rule set, per-IP rate-based rule |
| **AWS X-Ray** | Distributed tracing, service map |
| **Amazon CloudWatch** | Logs for Lambda and API Gateway |
| **AWS IAM** | Least-privilege execution role for the Lambda function |

---

## 3. Data model (DynamoDB)

Table **`Todos`**, status *Active*, **on-demand** capacity mode.

| Attribute | Type | Role |
|---|---|---|
| `userId` | String | **Partition key**: Cognito `sub` of the owner |
| `todoId` | String | **Sort key**: UUID of the task |
| `createdAt` | Number | Creation timestamp (epoch seconds) |
| `title` | String | Task description |
| `status` | String | `open` / `done` |

**Design decisions**

- `userId` as partition key: listing a user's tasks is a single `Query`, never a `Scan`.
- `userId` is taken from the verified JWT (`sub` claim), never from the request body, so a user cannot access another user's data.
- One **GSI** exists on the table for secondary access patterns. The current handler only uses the base table (a `Query` on `userId`), so the index is not queried yet.
- On-demand capacity: no provisioning and pay-per-request pricing, which fits an unpredictable workload.

![DynamoDB tables](docs/screenshots/01-dynamodb-tables.png)

*The `Todos` table: partition key `userId`, sort key `todoId`, one index.*

![DynamoDB item](docs/screenshots/02-dynamodb-item-todos.png)

*A stored item: `userId` (Cognito sub), `todoId`, `createdAt`, `status = open`.*

---

## 4. API reference

API **`TodosAPI`**, stage **`prod`**.
Base URL: `https://<api-id>.execute-api.eu-north-1.amazonaws.com/prod`

| Method | Path | Description | Success | Auth |
|---|---|---|---|---|
| `GET` | `/todos` | List the caller's tasks | `200` | Cognito JWT |
| `POST` | `/todos` | Create a task | `201` | Cognito JWT |
| `PUT` | `/todos/{id}` | Replace `title` and `status` of a task (fails if it does not exist) | `200` | Cognito JWT |
| `DELETE` | `/todos/{id}` | Delete a task | `200` | Cognito JWT |
| `OPTIONS` | `/todos`, `/todos/{id}` | CORS preflight (Mock integration) | `200` | None |

Every authenticated request must include `Authorization: <ID token>`.

**Request bodies (JSON)**

| Method | Body | Notes |
|---|---|---|
| `POST /todos` | `{"title": "Buy milk"}` | `status` is set to `open` and `createdAt` to the current epoch time; the response is the created item |
| `PUT /todos/{id}` | `{"title": "Buy milk", "status": "done"}` | Both fields are overwritten; an omitted `title` becomes `""` and an omitted `status` becomes `open` |

`DELETE` is idempotent: deleting an id that does not exist still returns `200`.

**Error responses**

| Code | Meaning |
|---|---|
| `400` | Unsupported request |
| `401` | Missing or invalid token (Cognito authorizer) |
| `403` | Blocked by AWS WAF (rate limit or malicious payload) |
| `500` | Internal error, logged in CloudWatch (this includes a `PUT` on a task that does not exist, because the failed condition is caught by the generic handler) |

![API Gateway resources](docs/screenshots/03-apigw-ressources.png)

*Resources and methods of `TodosAPI`. Methods use the Cognito authorizer, except `OPTIONS`.*

The API was deployed three times to the `prod` stage; the active deployment is the most recent one.

![API Gateway deployments](docs/screenshots/04-apigw-deploiements.png)

---

## 5. Security

### 5.1 Authentication with Amazon Cognito

- A **User Pool** (Essentials tier) in `eu-north-1` stores the users and issues signed JWT tokens.
- The app client **`TodosApp`** is a public client (no secret). Token lifetimes: ID token 60 min, access token 60 min, refresh token 5 days.
- API Gateway uses the authorizer **`CognitoAuth`** (type *Cognito User Pool*, token source `Authorization`). API Gateway verifies the token signature with the pool's public keys (JWKS), so Lambda only runs for authenticated callers.

![Cognito user pools](docs/screenshots/05-cognito-liste.png)

![Cognito user pool overview](docs/screenshots/06-cognito-presentation.png)

*User Pool overview with the OpenID Connect configuration and token signing keys.*

### 5.2 Protection with AWS WAF

Web ACL **`todos-waf`** is a regional web ACL in `eu-north-1`, associated with the REST API stage **`TodosAPI - prod`**.

![WAF web ACL](docs/screenshots/07-waf-web-acl-creee.png)

| Priority | Rule | Purpose | Action |
|---|---|---|---|
| 0 | `AWSManagedRulesSQLiRuleSet` | SQL injection detection | Rule actions |
| 1 | `AWSManagedRulesCommonRuleSet` | OWASP-style common threats (XSS, bad inputs) | Rule actions |
| 2 | `limite-ip` | Rate-based rule, per IP address | **Block** |

- Default action: **Allow**.
- Capacity used: **902 / 5000 WCU**.

![WAF rules](docs/screenshots/08-waf-regles.png)

![WAF associated resource](docs/screenshots/16-waf-associated-resource.png)

*Resource associated with the web ACL: the `prod` stage of `TodosAPI` (Amazon API Gateway REST API).*

---

## 6. Observability

Active tracing is enabled on the API Gateway stage and on the Lambda function.

**Service map:** `Client → TodosAPI/prod (API Gateway) → TodosHandler (Lambda)`

![X-Ray service map](docs/screenshots/09-xray-trace-map.png)

**API Gateway traces:** 52 traces in the last hour.

![X-Ray traces for API Gateway](docs/screenshots/10-xray-traces-api-gateway.png)

**Lambda traces:** 26 traces. `OPTIONS` preflight requests (about 2 ms) are answered by API Gateway and never reach Lambda, which explains the difference between the two counts.

![X-Ray query for Lambda](docs/screenshots/11-xray-requete-lambda.png)

![X-Ray traces for Lambda](docs/screenshots/12-xray-traces-lambda.png)

| Call | Status | Latency |
|---|---|---|
| `GET /todos` | 200 | about 0.08 s |
| `POST /todos` | 201 | about 1.1 s (probable cold start) |
| `OPTIONS /todos` | 200 | about 0.002 s |

**CloudWatch logs**

![CloudWatch log management](docs/screenshots/13-cloudwatch-logs.png)

---

## 7. Deployment instructions

All steps use the AWS Management Console in region **`eu-north-1`**.

### Prerequisites

- An AWS account with permissions for DynamoDB, Cognito, Lambda, API Gateway, WAF, IAM, X-Ray and CloudWatch.
- The AWS CLI v2 (only needed for the tests in section 8).

### Step 1: DynamoDB table

1. DynamoDB → **Create table**.
2. Table name `Todos`, partition key `userId` (String), sort key `todoId` (String).
3. Capacity mode **On-demand**.
4. After creation, add one **Global Secondary Index** for the extra access pattern (for example partition key `status` (String), sort key `createdAt` (Number)).

### Step 2: Cognito User Pool

1. Cognito → **Create user pool**, sign-in with email.
2. Create an app client named `TodosApp` as a **public client** (no client secret).
3. Enable the authentication flow **username and password** (`ALLOW_USER_PASSWORD_AUTH`) and refresh tokens.
4. Create a test user and set a permanent password.

### Step 3: Lambda function

1. IAM → create a role for Lambda with the managed policies `AWSLambdaBasicExecutionRole` and `AWSXRayDaemonWriteAccess`, plus this inline policy limited to the table:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query"],
      "Resource": [
        "arn:aws:dynamodb:eu-north-1:<account-id>:table/Todos",
        "arn:aws:dynamodb:eu-north-1:<account-id>:table/Todos/index/*"
      ]
    }
  ]
}
```

2. Lambda → **Create function** `TodosHandler`, runtime **Python 3.12**, using the role above.
3. Paste the code from [`src/lambda_function.py`](src/lambda_function.py) and click **Deploy**.
4. Configuration → Environment variables: `TABLE_NAME = Todos`.
5. Configuration → Monitoring and operations tools → enable **Active tracing** (X-Ray).

The handler ([`src/lambda_function.py`](src/lambda_function.py)) does the following:

- reads the user identity from `requestContext.authorizer.claims.sub` (the verified JWT), the HTTP method, the path parameter `id` and the JSON body from the proxy event;
- `GET` runs a `Query` on the partition key `userId`;
- `POST` creates an item with a generated UUID `todoId`, the given `title`, `status = open` and `createdAt`;
- `PUT` runs `update_item` on `(userId, todoId)` with the condition `attribute_exists(todoId)`;
- `DELETE` runs `delete_item` on `(userId, todoId)`;
- returns JSON with CORS headers; unsupported requests return `400` and unexpected exceptions return `500`.

### Step 4: API Gateway

1. API Gateway → **Create API** → REST API, name `TodosAPI`, regional endpoint.
2. **Authorizers** → create `CognitoAuth`: type *Cognito*, select the user pool, token source `Authorization`.
3. Create the resource `/todos` with methods `GET` and `POST`, and the child resource `/{id}` with `PUT` and `DELETE`:
   - integration type **Lambda function** with **Lambda proxy integration**, target `TodosHandler`;
   - authorization: `CognitoAuth`.
4. Add an `OPTIONS` method (**Mock** integration, no authorization) on `/todos` and `/{id}`, or use **Enable CORS**.
5. **Deploy API** to a new stage named `prod`.
6. Stage settings → Logs and tracing → enable **X-Ray tracing**.

### Step 5: AWS WAF

1. WAF → **Create web ACL** named `todos-waf`, resource type *Regional*, region `eu-north-1`.
2. Associate the web ACL with the API Gateway stage `prod`.
3. Add the managed rule groups `AWSManagedRulesSQLiRuleSet` and `AWSManagedRulesCommonRuleSet`.
4. Add a **rate-based rule** named `limite-ip`: aggregate by IP address, choose a request limit, action **Block**.
5. Set the default action to **Allow**.

### Step 6: Check observability

Open CloudWatch → X-Ray traces → Trace map and confirm that traces appear after a few requests.

---

## 8. Testing instructions

Set the variables (bash):

```bash
export API_URL="https://<api-id>.execute-api.eu-north-1.amazonaws.com/prod"
export CLIENT_ID="<app-client-id>"
```

**1. Get an ID token from Cognito**

```bash
export TOKEN=$(aws cognito-idp initiate-auth --region eu-north-1 \
  --auth-flow USER_PASSWORD_AUTH --client-id "$CLIENT_ID" \
  --auth-parameters USERNAME="<email>",PASSWORD="<password>" \
  --query "AuthenticationResult.IdToken" --output text)
```

**2. Call without a token** (expected: `401`)

```bash
curl -i "$API_URL/todos"
```

**3. CRUD with a token**

```bash
# Create (expected 201)
curl -i -X POST "$API_URL/todos" -H "Authorization: $TOKEN" \
  -H "Content-Type: application/json" -d '{"title": "Write the README"}'

# List (expected 200)
curl -i "$API_URL/todos" -H "Authorization: $TOKEN"

# Update (expected 200), replace <todoId> with the id returned by the create call
curl -i -X PUT "$API_URL/todos/<todoId>" -H "Authorization: $TOKEN" \
  -H "Content-Type: application/json" -d '{"title": "Write the README", "status": "done"}'

# Delete (expected 200)
curl -i -X DELETE "$API_URL/todos/<todoId>" -H "Authorization: $TOKEN"
```

**4. Rate-limit test with AWS WAF**

Linux / macOS:

```bash
for i in $(seq 1 450); do curl -s -o /dev/null -w "%{http_code}\n" "$API_URL/todos"; done
```

Windows (Command Prompt):

```
for /L %i in (1,1,450) do @curl -s -o nul -w "%{http_code}\n" https://<api-id>.execute-api.eu-north-1.amazonaws.com/prod/todos
```

Once the per-IP limit is exceeded, the responses switch from `401` to `403`. Then open WAF → `todos-waf` → dashboard and check the **Blocked** counter.

### Results

Burst of requests from one IP: the API answers `403`.

![curl load test](docs/screenshots/14-test-curl-403.png)

WAF dashboard after the test: **450 requests** inspected, **150 allowed**, **300 blocked**.

![WAF dashboard](docs/screenshots/15-waf-tableau-de-bord.png)

---

## 9. Cost and cleanup

- Lambda, DynamoDB on-demand, API Gateway and Cognito are billed per use, so the cost is close to zero for testing.
- **Watch out for:** AWS WAF, which has a fixed price per web ACL and per rule.

To avoid charges, delete in this order: web ACL, API, Lambda function, DynamoDB table, Cognito user pool, IAM role, CloudWatch log groups.

---

## 10. Limitations

- **CloudFront and a static frontend (S3)** are not part of this version: the AWS account verification required to create a CloudFront distribution was still pending. The API is called directly through API Gateway and protected by WAF.
- **DynamoDB Streams** are not used in this version.
- DynamoDB does not appear in the X-Ray service map because the Lambda code does not use the X-Ray SDK to instrument `boto3`.
- A `PUT` on a task that does not exist returns `500` instead of `404`, and request bodies are not validated.

## 11. What I learned

- Token-based authentication with Cognito and an API Gateway authorizer.
- Designing a DynamoDB table around its access patterns (partition key per user, GSI).
- Protecting an API with WAF: managed OWASP rule sets and rate limiting.
- Reading an X-Ray service map and spotting latency such as cold starts.
- Applying least-privilege IAM to a Lambda function.

**Possible improvements**

- Instrument the AWS SDK (`aws_xray_sdk`, `patch_all()`) so DynamoDB shows up in the service map.
- Return `404` for missing tasks, validate request bodies, and paginate `GET /todos` for large lists.
- Add CloudFront and an S3-hosted frontend once the account is verified.
- Enable API Gateway response caching (with the `Authorization` header in the cache key) and add DynamoDB Streams for event-driven processing.
- Add WAF geo-blocking and Bot Control.
- Deploy the whole stack as code with AWS SAM or Terraform.

---

## 12. Repository structure

```
.
├── README.md
├── src/
│   └── lambda_function.py        # Lambda handler (TodosHandler)
└── docs/
    ├── architecture.png          # diagram used in this README
    ├── architecture.drawio       # editable source
    └── screenshots/              # console screenshots (IDs blurred)
```

Account, API and user pool identifiers are blurred in the screenshots.
