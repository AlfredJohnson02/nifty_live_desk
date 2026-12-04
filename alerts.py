"""Alerts: console always; email (Gmail SMTP) and Telegram when configured and ALERTS_DRY_RUN=0."""
import json
import smtplib
import urllib.parse
import urllib.request
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from config import AlertConfig

GREEN, RED, AMBER = "#1a7f37", "#c62828", "#b26a00"


class Alerter:
    def __init__(self, cfg: AlertConfig, lot_size: int, quiet=False):
        self.cfg, self.lot, self.quiet = cfg, lot_size, quiet
        self.sent = []
        self.replay = False          # True while the desk catches up on earlier minutes: nothing is sent
        self.suppressed = []

    def __call__(self, kind, plan, ts, note=""):
        if self.replay:
            self.suppressed.append((ts, kind))
            return
        subject, text, html = self._format(kind, plan, ts, note)
        self.sent.append((ts, kind, subject))
        if not self.quiet:
            print(f"\n[{ts:%H:%M:%S}] {subject}\n{text}")
        if self.cfg.dry_run:
            return
        if self.cfg.email_to and self.cfg.gmail_user and self.cfg.gmail_app_password:
            self._email(subject, text, html)
        if self.cfg.telegram_bot_token and self.cfg.telegram_chat_id:
            self._telegram(f"{subject}\n{text}")

    def _format(self, kind, p, ts, note):
        col = GREEN if p.direction == "LONG" else RED
        arrow = "▲" if p.direction == "LONG" else "▼"
        if kind == "ENTRY":
            subject = f"{arrow} BUY {p.symbol} @ {p.entry:.2f} | SL {p.sl:.2f} | TGT {p.target:.2f}"
            lines = [p.describe(self.lot), "Trailing: at +1R move SL to entry, then trail under each 5-min low.",
                     "Why:"] + [f" - {r}" for r in p.reasons]
        elif kind == "SL_MOVED":
            subject = f"↗ {p.symbol}: stop now {p.sl:.2f}"
            col, lines = AMBER, [note]
        else:
            pnl = (p.exit_price - p.entry) * self.lot
            subject = f"■ EXIT {p.symbol} @ {p.exit_price:.2f} ({p.status}) P&L/lot Rs {pnl:+,.0f}"
            col = GREEN if pnl >= 0 else RED
            lines = [f"Entry {p.entry:.2f} -> exit {p.exit_price:.2f}, reason {p.status}"]
        text = "\n".join(lines)
        html = (f'<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.5;color:#222">'
                f'<p style="margin:0;font-size:20px;font-weight:bold;color:{col}">{subject}</p>'
                f'<p style="margin:2px 0 10px;font-size:12px;color:#666">{ts:%a %d %b %H:%M:%S} IST</p>'
                + "".join(f"<div>{l}</div>" for l in lines)
                + '<p style="margin:12px 0 0;font-size:11px;color:#888">Rule-based alert, not financial advice. '
                  'You place and manage the order yourself.</p></div>')
        return subject, text, html

    def _email(self, subject, text, html):
        msg = MIMEMultipart("alternative")
        msg["Subject"], msg["From"], msg["To"] = subject, self.cfg.gmail_user, self.cfg.email_to
        msg.attach(MIMEText(text, "plain"))
        msg.attach(MIMEText(html, "html"))
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as s:
                s.login(self.cfg.gmail_user, self.cfg.gmail_app_password)
                s.send_message(msg)
        except Exception as e:
            print(f"  ! email failed: {e}")

    def _telegram(self, text):
        url = f"https://api.telegram.org/bot{self.cfg.telegram_bot_token}/sendMessage"
        data = urllib.parse.urlencode({"chat_id": self.cfg.telegram_chat_id, "text": text}).encode()
        try:
            urllib.request.urlopen(urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"}),
                                   timeout=10).read()
        except Exception as e:
            print(f"  ! telegram failed: {e}")
