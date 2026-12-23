"""Publish alerts to the existing SNS topic."""

import aws


def format_notification(content):
    """Make {"subject", "message"} safe for SNS limits.

    Subjects: printable ASCII, one line, under 100 characters.
    Messages: at most 256 KB of UTF-8.
    """
    subject = " ".join(str(content.get("subject") or "").split())
    subject = subject.encode("ascii", "ignore").decode()[:99].strip()
    message = str(content.get("message") or "").strip()
    message = message.encode("utf-8")[:262144].decode("utf-8", "ignore")
    return {"Subject": subject or "SolarGuard alert", "Message": message}


def publish_alert(content):
    """Publish one notification.

    Args:
        content (dict): {"subject": str, "message": str}.

    Returns a result dict with 'status' ('published', 'failed' or
    'not_configured') and 'message_id'. 'published' means SNS accepted the
    message; it does not confirm that an email arrived.
    """
    try:
        config = aws.require_aws_mode()
        if not config["topic_arn"]:
            raise aws.ConfigurationError("SOLARGUARD_SNS_TOPIC_ARN is not set.")
        notification = format_notification(content)
        if not notification["Message"]:
            raise aws.ConfigurationError("The message is empty.")
        response = aws.get_client("sns").publish(
            TopicArn=config["topic_arn"], **notification)
        message_id = response.get("MessageId")
        if not message_id:
            return {"success": False, "status": "failed", "message_id": None,
                    "error": "SNS returned no message ID.",
                    "error_code": "NoMessageId"}
        return aws.success(status="published", message_id=message_id)
    except Exception as error:
        configuration = isinstance(error, aws.ConfigurationError)
        return aws.failure(
            error, message_id=None,
            status="not_configured" if configuration else "failed")
