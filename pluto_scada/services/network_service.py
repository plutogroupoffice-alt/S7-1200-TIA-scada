"""عناوين الدخول إلى النظام من أجهزة المصنع على نفس الشبكة (LAN).

النظام يُخدَم على جهاز واحد (جهاز التشغيل/السيرفر)، وبقية الأجهزة على نفس الراوتر
تفتح نفس الشاشات بالمتصفح على عنوان الجهاز داخل الشبكة المحلية — لا تنصيب ولا
إنترنت. هذا الملف يكتشف عناوين الجهاز الفعلية حتى تعرضها الواجهة بدل أن يخمّنها
المستخدم، ويراعي حالة الجهاز بكرتَي شبكة (شبكة الخط + شبكة المكتب).
"""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import sys
from typing import Any

# منفذ التشغيل الافتراضي للنسخة المكتبية (desktop_launcher)
DEFAULT_PORT = 8095


def _is_usable(ip: str) -> bool:
    """نستبعد loopback والعناوين الخاصة بالحاويات والوهمية."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    # 169.254.x.x = لا يوجد DHCP؛ 172.17.x.x غالباً Docker
    if ip.startswith("169.254.") or ip.startswith("172.17."):
        return False
    return addr.is_private or addr.is_global


def _outbound_ip() -> str | None:
    """العنوان الذي يستخدمه الجهاز للخروج — أدق عنوان «رئيسي» بلا إرسال أي حزمة."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(0.4)
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def _hostname_ips() -> list[str]:
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return [info[4][0] for info in infos]


def _windows_ipconfig_ips() -> list[str]:
    """كل عناوين كروت الشبكة على ويندوز — الجهاز الصناعي غالباً بكرتَي شبكة."""
    if not sys.platform.startswith("win"):
        return []
    try:
        raw = subprocess.run(
            ["ipconfig"], capture_output=True, timeout=4, text=True, encoding="cp1256", errors="ignore"
        ).stdout
    except Exception:
        try:
            raw = subprocess.run(["ipconfig"], capture_output=True, timeout=4, text=True).stdout
        except Exception:
            return []
    return re.findall(r"IPv4[^:]*:\s*([0-9]{1,3}(?:\.[0-9]{1,3}){3})", raw or "")


def lan_addresses(port: int | None = None) -> list[dict[str, Any]]:
    """عناوين IPv4 الصالحة للدخول من الشبكة المحلية، الرئيسي أولاً."""
    port = int(port or DEFAULT_PORT)
    primary = _outbound_ip()
    found: list[str] = []
    for ip in [primary, *_hostname_ips(), *_windows_ipconfig_ips()]:
        if ip and ip not in found and _is_usable(ip):
            found.append(ip)
    if primary and primary in found:
        found.remove(primary)
        found.insert(0, primary)
    return [
        {
            "ip": ip,
            "url": f"http://{ip}:{port}",
            "loopback": False,
            "recommended": idx == 0,
            "scope": "LAN",
        }
        for idx, ip in enumerate(found)
    ]


def access_info(port: int | None = None, request_host: str | None = None) -> dict[str, Any]:
    """بيانات الدخول: عنوان هذا الجهاز، عنوان الأجهزة الأخرى، وتلميح عربي.

    `request_host` احتياطي ذكي: لو فشل اكتشاف كروت الشبكة (صلاحيات مقيدة مثلاً)
    وكان الطلب نفسه قادماً بعنوان IP على الشبكة، فذاك العنوان هو الصحيح — لأنه
    العنوان الذي وصل منه المستخدم فعلاً.
    """
    port = int(port or DEFAULT_PORT)
    urls = lan_addresses(port)
    if not urls and request_host:
        host_ip = request_host.split(":")[0].strip()
        if _is_usable(host_ip):
            urls = [
                {
                    "ip": host_ip,
                    "url": f"http://{host_ip}:{port}",
                    "loopback": False,
                    "recommended": True,
                    "scope": "LAN",
                }
            ]
    try:
        hostname = socket.gethostname()
    except OSError:
        hostname = ""
    return {
        "port": port,
        "hostname": hostname,
        "local_url": f"http://127.0.0.1:{port}",
        "urls": urls,
        "primary_url": urls[0]["url"] if urls else None,
        "lan_ready": bool(urls),
        "detected_by": "interface" if urls and urls[0]["ip"] != (request_host or "").split(":")[0] else ("request" if urls else "none"),
        "hint_ar": (
            "افتح الرابط من متصفح أي جهاز على نفس الراوتر. الجهاز الذي يعمل عليه النظام "
            "يجب أن يسمح بالمنفذ في جدار الحماية (المثبِّت يضيف القاعدة تلقائياً)."
        ),
    }
