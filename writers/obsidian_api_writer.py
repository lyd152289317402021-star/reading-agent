"""通过 Obsidian Local REST API 写回 Vault。

参考：https://github.com/coddingtonbear/obsidian-local-rest-api

- 默认 HTTPS 自签名证书，verify=False（仅本机访问，先求能跑通）
- 鉴权：Authorization: Bearer <key>
- 写入接口：PUT /vault/{path}  Content-Type: text/markdown
"""

from __future__ import annotations

import logging
import os
import urllib.parse
from datetime import datetime
from pathlib import PurePosixPath
from typing import Optional

import requests
import urllib3

logger = logging.getLogger(__name__)


class ObsidianApiWriter:
    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        output_folder: str = "",
        verify_ssl: bool = False,
        timeout: int = 30,
    ):
        self.api_url = (api_url or os.getenv("OBSIDIAN_API_URL", "")).rstrip("/")
        self.api_key = api_key if api_key is not None else os.getenv("OBSIDIAN_API_KEY", "")
        # 在 Vault 中的目标根目录，例如 "精测电子/Agent输出"
        self.output_folder = output_folder.strip("/").strip("\\")
        self.verify_ssl = verify_ssl
        self.timeout = timeout

        if not self.verify_ssl:
            # 仅在用户显式关闭校验时静音相应警告，避免污染日志
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def is_configured(self) -> bool:
        return bool(self.api_url and self.api_key)

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "text/markdown; charset=utf-8",
        }

    def _full_vault_path(self, filename: str) -> str:
        # Obsidian Local REST API 用 vault 内部的 POSIX 风格相对路径
        rel = PurePosixPath(self.output_folder) / filename
        return str(rel)

    def write(self, filename: str, content: str) -> bool:
        if not self.is_configured():
            logger.error("Obsidian API 未正确配置（缺少 URL 或 KEY），改为放弃本次写入。")
            return False

        vault_path = self._full_vault_path(filename)
        url = f"{self.api_url}/vault/{urllib.parse.quote(vault_path)}"
        try:
            r = requests.put(
                url,
                data=content.encode("utf-8"),
                headers=self._headers(),
                timeout=self.timeout,
                verify=self.verify_ssl,
                # 同 Ollama：Obsidian Local REST API 只在本机监听，强制绕过 HTTP_PROXY
                proxies={"http": "", "https": ""},
            )
            if r.status_code in (200, 201, 204):
                logger.info("Obsidian API 写入成功：%s", vault_path)
                return True
            logger.error(
                "Obsidian API 写入失败：%s -> %s %s",
                vault_path, r.status_code, r.text[:200],
            )
            return False
        except Exception as e:
            logger.exception("Obsidian API 写入异常：%s", e)
            return False

    def write_daily(self, content: str, day: Optional[datetime] = None) -> bool:
        day = day or datetime.now()
        filename = f"每日更新/{day.strftime('%Y-%m-%d')}.md"
        return self.write(filename, content)
