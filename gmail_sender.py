"""
寄信模組（支援 Gmail 應用程式密碼 SMTP，並相容 Brevo HTTP API）

預設使用 Gmail 應用程式密碼（最簡單、免費、免註冊第三方服務）：
  GMAIL_ADDRESS       寄件人的 Gmail 信箱（例：yourname@gmail.com）
  GMAIL_APP_PASSWORD  Google 帳號申請的 16 碼應用程式密碼（不含空白或含空白皆可）

選配備援（若未設 GMAIL_APP_PASSWORD，改走 Brevo HTTP API）：
  BREVO_API_KEY       Brevo 的 API 金鑰
"""

import os
import smtplib
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr
import requests

BREVO_URL = "https://api.brevo.com/v3/smtp/email"


def _sender_email() -> str:
    for key in ("GMAIL_ADDRESS", "SENDER_EMAIL"):
        v = os.environ.get(key, "").strip()
        if v:
            return v
    raise RuntimeError(
        "找不到寄件人信箱（GMAIL_ADDRESS）。請到 GitHub 倉庫 Settings → Secrets 補上 GMAIL_ADDRESS。"
    )


def send_html_mail(
    to: str,
    subject: str,
    html_body: str,
    sender_name: str = "每日股票晨報",
    cc=None,
) -> str:
    """寄 HTML 郵件。
    優先使用 Gmail 應用程式密碼（SMTP SSL 465）；若未設定則嘗試 Brevo HTTP API。
    """
    if cc is None:
        cc_list = []
    elif isinstance(cc, str):
        cc_list = [cc.strip()] if cc.strip() else []
    else:
        cc_list = [str(c).strip() for c in cc if c and str(c).strip()]

    sender = _sender_email()
    target_to = (to or "").strip() or sender

    app_pw = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if app_pw:
        return _send_via_gmail_smtp(sender, app_pw, target_to, subject, html_body, sender_name, cc_list)

    brevo_key = os.environ.get("BREVO_API_KEY", "").strip()
    if brevo_key:
        return _send_via_brevo(sender, brevo_key, target_to, subject, html_body, sender_name, cc_list)

    raise RuntimeError(
        "找不到寄信密碼（GMAIL_APP_PASSWORD 或 BREVO_API_KEY）。"
        "請到 GitHub 倉庫 Settings → Secrets and variables → Actions 新增 GMAIL_APP_PASSWORD。"
    )


def _send_via_gmail_smtp(
    sender: str,
    app_password: str,
    to: str,
    subject: str,
    html_body: str,
    sender_name: str,
    cc_list: list,
) -> str:
    """透過 Gmail SMTP SSL (465) 寄信。"""
    msg = MIMEText(html_body, "html", "utf-8")
    msg["From"] = formataddr((str(Header(sender_name, "utf-8")), sender))
    msg["To"] = to
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    msg["Subject"] = str(Header(subject, "utf-8"))

    all_recipients = [to] + cc_list
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
            server.login(sender, app_password)
            server.sendmail(sender, all_recipients, msg.as_string())
    except smtplib.SMTPAuthenticationError as e:
        raise RuntimeError(
            "Gmail 登入失敗：請確認 GMAIL_ADDRESS 與 16 碼 GMAIL_APP_PASSWORD 是否貼正確，"
            "且這組是「應用程式密碼」，不是原本的 Google 登入密碼。"
        ) from e
    return f"gmail-smtp(to={to})"


def _send_via_brevo(
    sender: str,
    api_key: str,
    to: str,
    subject: str,
    html_body: str,
    sender_name: str,
    cc_list: list,
) -> str:
    """透過 Brevo HTTP API 寄信（備援方案）。"""
    payload = {
        "sender": {"name": sender_name, "email": sender},
        "to": [{"email": to}],
        "subject": subject,
        "htmlContent": html_body,
    }
    if cc_list:
        payload["cc"] = [{"email": c} for c in cc_list]

    r = requests.post(
        BREVO_URL,
        headers={
            "api-key": api_key,
            "content-type": "application/json",
            "accept": "application/json",
        },
        json=payload,
        timeout=30,
    )
    if r.status_code >= 300:
        raise RuntimeError(f"Brevo 寄信失敗 {r.status_code}: {r.text[:300]}")
    data = r.json() if r.text else {}
    return data.get("messageId", f"brevo(status={r.status_code})")


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    target = os.environ.get("RECIPIENT_EMAIL") or os.environ.get("GMAIL_ADDRESS", "")
    mid = send_html_mail(
        to=target,
        subject="【測試】每日股票晨報寄信測試",
        html_body="<h2>設定成功！</h2><p>收到這封信，代表你的每日股票晨報已經可以正常寄出。</p>",
    )
    print(f"寄送完成：{mid}")
