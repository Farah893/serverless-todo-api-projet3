import json, os, uuid, time
from decimal import Decimal
import boto3
from boto3.dynamodb.conditions import Key

table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])

HEADERS = {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": "*",
}

def to_json(value):
    # DynamoDB returns numbers as Decimal
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    raise TypeError(f"Type not serializable: {type(value)}")

def resp(code, body):
    return {"statusCode": code, "headers": HEADERS, "body": json.dumps(body, default=to_json)}

def handler(event, context):
    # userId comes from the verified Cognito JWT, never from the client
    user_id = event["requestContext"]["authorizer"]["claims"]["sub"]
    method = event["httpMethod"]
    todo_id = (event.get("pathParameters") or {}).get("id")
    body = json.loads(event["body"]) if event.get("body") else {}

    try:
        if method == "GET":
            r = table.query(KeyConditionExpression=Key("userId").eq(user_id))
            return resp(200, r["Items"])

        if method == "POST":
            item = {
                "userId": user_id,
                "todoId": str(uuid.uuid4()),
                "title": body.get("title", ""),
                "status": "open",
                "createdAt": int(time.time()),
            }
            table.put_item(Item=item)
            return resp(201, item)

        if method == "PUT" and todo_id:
            r = table.update_item(
                Key={"userId": user_id, "todoId": todo_id},
                UpdateExpression="SET title = :t, #s = :s",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":t": body.get("title", ""),
                    ":s": body.get("status", "open"),
                },
                ConditionExpression="attribute_exists(todoId)",
                ReturnValues="ALL_NEW",
            )
            return resp(200, r["Attributes"])

        if method == "DELETE" and todo_id:
            table.delete_item(Key={"userId": user_id, "todoId": todo_id})
            return resp(200, {"deleted": todo_id})

        return resp(400, {"error": "Unsupported request"})
    except Exception as e:
        print(e)
        return resp(500, {"error": "Internal error"})
