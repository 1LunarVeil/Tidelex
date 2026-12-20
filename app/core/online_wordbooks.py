"""在线词本目录：内置核对过的真实词表链接，用户联网时可按需下载。

安全约定：
- 目录中的 URL 全部是代码里的固定常量（锁定 qwerty-learner 仓库 commit），
  不接受任何用户传入的 URL / host / path；接口只接受目录里的 id。
- 请求前校验：必须 https、host 必须在白名单（raw.githubusercontent.com）、
  解析地址必须为公网（拒绝回环/私有/链路本地/保留地址）、不跟随重定向。
- 下载后校验文件大小上限与 SHA-256（与目录中登记值一致）后才解析。
- 数据来源 qwerty-learner（GPL-3.0），由用户主动从上游仓库下载到本机，
  不随本软件分发；界面与文档标注来源与许可。
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import posixpath
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import grading, vocab

QWERTY_COMMIT = "06dcad0c3dfc25e709dfe0413483c03d4277f8da"
QWERTY_BASE = (
    f"https://raw.githubusercontent.com/Kaiyiwing/qwerty-learner/{QWERTY_COMMIT}/public/dicts/"
)
QWERTY_REPO = "https://github.com/Kaiyiwing/qwerty-learner"
QWERTY_LICENSE = "GPL-3.0"

ALLOWED_HOST = "raw.githubusercontent.com"
MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = 25


@dataclass(frozen=True)
class CatalogItem:
    id: str
    name: str
    description: str
    category: str
    filename: str
    words: int
    size: int
    sha256: str
    # 本地词本 id（与 ECDICT 内置词本同名时共用同一个槽位，避免重复列出）
    local_id: str = ""

    @property
    def canonical_id(self) -> str:
        return self.local_id or self.id

    @property
    def url(self) -> str:
        # 固定常量拼接，不接受外部输入
        return QWERTY_BASE + self.filename


# 目录：文件、大小、SHA-256 均已在 2026-12 实测核对（锁定 commit，避免上游变动）
CATALOG: tuple[CatalogItem, ...] = (
    CatalogItem("online-cet4", "四级词汇（CET-4）", "大学英语四级核心词汇", "四级",
                "CET4_T.json", 2607, 499501,
                "733dd9f9c05ed9e3c35fbd65608e4e061e2d34c461723e057513e346562992de",
                "cet4"),
    CatalogItem("online-cet6", "六级词汇（CET-6）", "大学英语六级核心词汇", "六级",
                "CET6_T.json", 2345, 481442,
                "ed5e76b945b7c7bc567a75d44a6eaeda137c767960121057deab52593e245d6e",
                "cet6"),
    CatalogItem("online-kaoyan", "考研英语核心词汇", "考研英语高频大纲词（2024 版）", "考研",
                "KaoYan_2024.json", 3731, 786996,
                "8dbd1f3c96e2543cbb82c66b1f8364a4f2a2c2a71f0019400c5f77e3721a79a6",
                "kaoyan-core"),
    CatalogItem("online-kaoyan-hongbaoshu", "考研红宝书 2025", "考研英语红宝书 2025 词表", "考研",
                "2025KaoYanHongBaoShu.json", 6705, 1309181,
                "84278679aa8034deac028f87d585ca2d5c6ec7f35ccb9ebec07cf2911593662f",
                "kaoyan-hongbaoshu"),
    CatalogItem("online-english2", "考研英语二词汇", "英语二真题高频词与短语", "考研",
                "English_II.json", 4559, 706296,
                "add43d00557cf1d587c10f426b284e3381dff3e485a58fe8c62702be129398f9",
                "kaoyan-english2"),
    CatalogItem("online-gaokao", "高考 3500 词", "高考英语 3500 核心词汇", "高考",
                "GaoKao_3500.json", 3893, 680006,
                "af8604132637fe0143a39d108f80908d95e362f8fe98d46b2442bb08195dbb80",
                "gaokao-3500"),
    CatalogItem("online-ielts", "雅思词汇（IELTS）", "雅思备考核心词汇（DuckCircle）", "雅思",
                "DuckCircle_IELTS.json", 2644, 545829,
                "4b59c8991f48fd23bd8e8d2f6516de2652b1394a516f65486d9355948593282d",
                "ielts"),
    CatalogItem("online-toefl", "托福词汇（TOEFL）", "托福分类核心词汇", "托福",
                "Categorized_TOEFL_Vocabulary_by_Zhanghongyan.json", 4123, 765638,
                "acd52e3ef02833b81a3af2ef793c7c820cfeb40b7d3970be4614774437f9eafc",
                "toefl"),
    CatalogItem("online-gre", "GRE 词汇", "GRE 核心词汇 3", "GRE",
                "GRE_3_T.json", 6515, 1155002,
                "728890a7e9e766c2a07c02b9c8ac638274cf04b096e15ed8cd6abc0723366e40",
                "gre"),
)

_BY_ID = {item.id: item for item in CATALOG}


class CatalogError(RuntimeError):
    """在线词本下载/校验失败。"""


def get_item(item_id: str) -> CatalogItem | None:
    return _BY_ID.get(item_id)


def installed_ids() -> set[str]:
    return {w["id"] for w in vocab.list_wordbooks()}


def is_installed(item: CatalogItem) -> bool:
    """词本是否已经在本机存在（在线下载、ECDICT 构建或用户导入任一来源）。"""
    installed = installed_ids()
    return item.canonical_id in installed or item.id in installed


def catalog_local_ids() -> set[str]:
    """在线目录占用的本地词本 id（避免用户导入与目录词本撞 id）。"""
    return {item.canonical_id for item in CATALOG}


def catalog_for_client() -> list[dict]:
    installed = installed_ids()
    return [
        {
            "id": item.id,
            "local_id": item.canonical_id,
            "name": item.name,
            "description": item.description,
            "category": item.category,
            "words": item.words,
            "size": item.size,
            "installed": item.canonical_id in installed or item.id in installed,
            "source": "qwerty-learner",
            "license": QWERTY_LICENSE,
            "source_url": QWERTY_REPO,
        }
        for item in CATALOG
    ]


# ---------------- 下载安全校验 ----------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise CatalogError(f"下载地址返回重定向（{code}），已拒绝跟随")


def _ensure_public_host(host: str) -> None:
    """校验解析目标全部是公网地址（拒绝回环/私网/链路本地/保留）。"""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise CatalogError("DNS 解析失败，请检查网络连接") from exc
    if not infos:
        raise CatalogError("DNS 没有返回地址")
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise CatalogError("解析到无效地址") from exc
        if getattr(ip, "ipv4_mapped", None) is not None:
            ip = ip.ipv4_mapped
        if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
            raise CatalogError("拒绝访问非公网地址")  # CGNAT
        if ip.version == 6 and ip in ipaddress.ip_network("fec0::/10"):
            raise CatalogError("拒绝访问非公网地址")  # IPv6 site-local
        if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local:
            raise CatalogError("拒绝访问非公网地址")


def validate_catalog_url(url: str) -> str:
    """只允许目录内的固定 https URL。"""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise CatalogError("只允许 https 下载地址")
    if (parsed.hostname or "").lower() != ALLOWED_HOST:
        raise CatalogError(f"不允许的下载主机：{parsed.hostname}")
    if parsed.port not in (None, 443):
        raise CatalogError("下载地址端口不在白名单内")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise CatalogError("下载地址格式不合法")
    fixed_prefix = f"/Kaiyiwing/qwerty-learner/{QWERTY_COMMIT}/public/dicts/"
    norm = posixpath.normpath(parsed.path)
    if not norm.startswith(fixed_prefix.rstrip("/") + "/"):
        raise CatalogError("下载路径不在白名单内")
    if "/../" in parsed.path or parsed.path.endswith("/..") or "%2e" in parsed.path.lower():
        raise CatalogError("下载路径包含非法片段")
    return url


def _download(item: CatalogItem) -> bytes:
    url = validate_catalog_url(item.url)
    _ensure_public_host(ALLOWED_HOST)
    # GitHub 为公网，允许继承系统代理（企业网络常见）
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.ProxyHandler())
    req = urllib.request.Request(url, headers={"User-Agent": "Tidelex/1.0 (online-wordbook)"})
    try:
        with opener.open(req, timeout=TIMEOUT) as resp:
            length = resp.headers.get("Content-Length")
            if length and int(length) > MAX_BYTES:
                raise CatalogError("词本文件超过大小上限")
            data = resp.read(MAX_BYTES + 1)
    except CatalogError:
        raise
    except urllib.error.HTTPError as exc:
        raise CatalogError(f"下载失败：HTTP {exc.code}") from exc
    except Exception as exc:
        logging.getLogger("tidelex.online").warning("wordbook download failed: %r", exc)
        raise CatalogError("下载失败，请检查网络后重试") from exc
    if len(data) > MAX_BYTES:
        raise CatalogError("词本文件超过大小上限")
    if len(data) != item.size:
        raise CatalogError("词本文件大小与目录登记不一致，已中止")
    digest = hashlib.sha256(data).hexdigest()
    if digest != item.sha256:
        raise CatalogError("词本文件校验失败（SHA-256 不一致），已中止")
    return data


# ---------------- 解析与导入 ----------------


def _phones(value: str | None) -> str | None:
    v = (value or "").strip()
    if not v:
        return None
    return v if v.startswith("/") else f"/{v}/"


def qwerty_to_entries(raw: list) -> list[dict]:
    entries: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        head = str(item.get("name") or item.get("word") or "").strip()
        if not head or len(head) > 60:
            continue
        trans = item.get("trans") or []
        if isinstance(trans, str):
            trans = [trans]
        trans = [str(t).strip() for t in trans if str(t).strip()][:6]
        if not trans:
            continue
        pos = grading.detect_pos_from_trans(trans)
        entries.append({
            "headword": head,
            "trans": trans,
            "pos": pos,
            "ipa_uk": _phones(item.get("ukphone")),
            "ipa_us": _phones(item.get("usphone")),
            "exchange": None,
            "freq_rank": None,
            "tag": "",
        })
    # 按 headword 去重，保留义项更多的那条
    seen: dict[str, dict] = {}
    for e in entries:
        key = vocab.sw(e["headword"])
        if key not in seen or len(e["trans"]) > len(seen[key]["trans"]):
            seen[key] = e
    return list(seen.values())


def download_and_import(item_id: str) -> dict:
    item = get_item(item_id)
    if item is None:
        raise CatalogError("词本不在在线目录中")
    existing = vocab.get_wordbook(item.canonical_id)
    if existing and existing.get("kind") != "online":
        raise CatalogError("该词本已在本机存在（内置或导入词本），请先在词本页删除后再下载")
    data = _download(item)
    try:
        raw = json.loads(data.decode("utf-8-sig"))
    except Exception as exc:
        raise CatalogError("词本文件不是合法 JSON") from exc
    if not isinstance(raw, list):
        raise CatalogError("词本格式无法识别")
    entries = qwerty_to_entries(raw)
    if len(entries) < 50:
        raise CatalogError("解析出的词条过少，疑似文件损坏")
    payload = {
        "id": item.canonical_id,
        "name": item.name,
        "description": f"{item.description} · 来源 qwerty-learner（GPL-3.0）",
        "entries": entries,
        "source": "qwerty-learner",
        "kind": "online",
    }
    try:
        vocab.save_payload_file(payload, subdir="online")
        result = vocab.load_wordbook(payload, overwrite=True)
    except Exception as exc:
        logging.getLogger("tidelex.online").warning("wordbook import failed: %r", exc)
        raise CatalogError("词本已下载但导入失败，请稍后重试") from exc
    return {
        "id": item.canonical_id,
        "catalog_id": item.id,
        "name": item.name,
        "inserted": result.get("inserted", 0),
        "updated": result.get("updated", 0),
        "total": result.get("total", len(entries)),
        "source": "qwerty-learner",
        "license": QWERTY_LICENSE,
    }
