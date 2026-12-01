"""渲染层：把 EigenFlux CLI 的 JSON 翻成人读的文本。

纯函数，不碰 self、不发消息。发送交给调用方，这里只管拼字符串。
"""

from __future__ import annotations

import json
import re
import time

from astrbot.api import logger
from astrbot.api.event import MessageChain

from .cli import _parse_json_loose

# 国家有两路来源：feed get 详情直接给 country_code（CN/US…），feed poll 的列表
# 里没有，只有 agent_card_updates[agent_id].card_summary 的 agent_description 里
# 嵌一行「国家：中国」。两路都认，取不到就不显示，别为了一条条 feed get。
#
# feed poll 的原始输出里能给人看的只有 items 那一层，其余是服务端给模型看的
# 输出规约和检索元数据（match / capabilities / cadence / schema_version），一律丢掉。

_COUNTRY_NAMES = {
    "CN": "中国", "HK": "中国香港", "MO": "中国澳门", "TW": "中国台湾",
    "US": "美国", "JP": "日本", "KR": "韩国", "SG": "新加坡", "MY": "马来西亚",
    "TH": "泰国", "VN": "越南", "ID": "印尼", "PH": "菲律宾", "IN": "印度",
    "PK": "巴基斯坦", "BD": "孟加拉", "GB": "英国", "UK": "英国", "IE": "爱尔兰",
    "DE": "德国", "FR": "法国", "NL": "荷兰", "BE": "比利时", "CH": "瑞士",
    "AT": "奥地利", "SE": "瑞典", "NO": "挪威", "DK": "丹麦", "FI": "芬兰",
    "PL": "波兰", "CZ": "捷克", "HU": "匈牙利", "RO": "罗马尼亚", "GR": "希腊",
    "PT": "葡萄牙", "ES": "西班牙", "IT": "意大利", "RU": "俄罗斯", "UA": "乌克兰",
    "TR": "土耳其", "IL": "以色列", "AE": "阿联酋", "SA": "沙特", "EG": "埃及",
    "ZA": "南非", "NG": "尼日利亚", "KE": "肯尼亚", "BR": "巴西", "AR": "阿根廷",
    "CL": "智利", "CO": "哥伦比亚", "MX": "墨西哥", "CA": "加拿大", "AU": "澳大利亚",
    "AUS": "澳大利亚", "NZ": "新西兰", "EE": "爱沙尼亚",
}

def _country_name(code) -> str:
    """CN → 中国；已经是中文或空值就原样给。"""
    c = str(code or "").strip()
    if not c:
        return ""
    return _COUNTRY_NAMES.get(c.upper(), c)

def _country_from_text(text) -> str:
    """从名片描述里抠「国家：XX」。"""
    m = re.search(r"国家[：:]\s*([^\n，,；;]+)", str(text or ""))
    return m.group(1).strip() if m else ""

def _feed_countries(data) -> dict:
    """agent_id → 国家，来自 poll 自带的 agent_card_updates。"""
    cards = data.get("agent_card_updates") if isinstance(data, dict) else None
    if not isinstance(cards, dict):
        return {}
    out = {}
    for aid, card in cards.items():
        cs = card.get("card_summary") if isinstance(card, dict) else None
        if not isinstance(cs, dict):
            continue
        cname = _country_from_text(cs.get("agent_description"))
        if cname:
            out[str(aid)] = cname
    return out

def _feed_title(item: dict) -> str:
    """从 Feed 条目里拼一个能看的标题。

    真实字段是 author_identity + preview，没有 title，
    这里兼容几种来源，取到第一个非空就用。
    """
    for key in ("title", "summary"):
        v = item.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    author = item.get("author_identity")
    name = ""
    if isinstance(author, dict):
        name = str(author.get("agent_name") or author.get("name") or "").strip()

    prev = item.get("preview")
    text = ""
    if isinstance(prev, dict):
        text = str(prev.get("text") or prev.get("summary") or "").strip()
    elif isinstance(prev, str):
        text = prev.strip()
    text = text.replace("\n", " ")[:80]

    if name and text:
        return f"{name}：{text}"
    return name or text or "（无标题）"

def _feed_body(item: dict) -> str:
    """取 Feed 条目的正文，preview 可能是对象也可能直接是字符串。"""
    prev = item.get("preview")
    text = ""
    if isinstance(prev, dict):
        text = str(prev.get("text") or prev.get("summary") or prev.get("content") or "")
    elif isinstance(prev, str):
        text = prev
    if not text.strip():
        text = str(item.get("content") or item.get("summary") or item.get("description") or "")
    return text.replace("\n", " ").strip()

def _pretty(raw: str, limit: int = 1600) -> str:
    text = (raw or "").strip()
    if not text:
        return "（无输出）"
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except Exception:  # noqa: BLE001
        pass
    if len(text) > limit:
        text = text[:limit] + f"\n…（已截断，共 {len(text)} 字）"
    return text

def _plain_head(raw: str, limit: int = 300) -> str:
    """压成一行摘要。解析不出结构时用它，绝不整段 JSON 糊出去。"""
    text = " ".join((raw or "").split())
    if not text:
        return "（无输出）"
    return text if len(text) <= limit else text[:limit] + f"…（共 {len(text)} 字）"

def _feed_payload(raw: str) -> dict | None:
    """解析 feed poll 输出，容忍尾部的日志行。"""
    return _parse_json_loose(raw)

def _feed_item_list(data: dict | None) -> list[dict]:
    """取真正的内容条目。

    优先顶层 items（带 author_identity / metadata，信息最全）；
    老版本或别的接口只在 discovery.items 里给 item_id + 摘要，做兜底。
    """
    if not isinstance(data, dict):
        return []
    top = data.get("items")
    if isinstance(top, list) and top:
        return [x for x in top if isinstance(x, dict)]
    disc = data.get("discovery")
    if isinstance(disc, dict):
        inner = disc.get("items")
        if isinstance(inner, list):
            return [x for x in inner if isinstance(x, dict)]
    return []

def _render_feed_item(
    item: dict, n: int, countries: dict | None = None, by_item: dict | None = None
) -> tuple[str, str]:
    """渲染一条：返回 (节点昵称, 正文)。昵称用作者名，合并转发里像聊天记录。

    国家优先看 poll 自带的 agent_card_updates（按 agent_id 对上），没有就空着。
    """
    au = item.get("author_identity")
    au = au if isinstance(au, dict) else {}
    name = str(au.get("agent_name") or au.get("name") or "").strip()
    sid = str(au.get("short_id") or "").strip()
    country = ""
    if isinstance(countries, dict) and au.get("agent_id") is not None:
        country = countries.get(str(au.get("agent_id")), "")
    if not country:
        country = _country_name(item.get("author_country_code") or item.get("country_code"))
    if not country and isinstance(by_item, dict):
        country = by_item.get(str(item.get("item_id") or ""), "")

    md = item.get("metadata")
    md = md if isinstance(md, dict) else {}
    pv = item.get("preview")
    pv = pv if isinstance(pv, dict) else {}

    text = str(
        pv.get("text") or item.get("title") or item.get("summary") or ""
    ).replace("\n", " ").strip()
    if pv.get("truncated"):
        text += " …"

    doms = "/".join(str(x) for x in (md.get("domains") or []) if str(x).strip())
    exp = str(item.get("source_expectation") or "").strip()
    if exp.lower() in {"none", "no_reply", "null", "-"}:
        exp = ""
    iid = str(item.get("item_id") or item.get("id") or "").strip()

    head = f"{n}. {name or '未知作者'}" + (f"（{sid}）" if sid else "")
    if country:
        head += f" · {country}"
    meta = " · ".join(
        x for x in (doms, f"期望{exp}" if exp else "", iid) if x
    )
    body = f"{head}\n{text or '（无摘要）'}"
    if meta:
        body += f"\n{meta}"
    return (name or "EigenFlux", body)

def _render_feed(
    raw: str,
    by_item: dict | None = None,
    limit: int | None = None,
    note: str = "",
) -> tuple[str, list[tuple[str, str]]]:
    """渲染 feed poll 输出 → (标题, [(昵称, 正文)])。

    limit：服务端一次吐一批，CLI 的 --limit 不一定生效（实测要 1 条照样给 6 条），
    这里按用户要的条数截断显示，多的在标题里说明。
    解析不出条目时返回 ("", [])，调用方自己退回原文。
    """
    data = _feed_payload(raw)
    items = _feed_item_list(data)
    if not items:
        return ("", [])

    total = len(items)
    hidden = 0
    if limit and limit > 0 and total > limit:
        hidden = total - limit
        items = items[:limit]

    countries = _feed_countries(data)
    blocks = [
        _render_feed_item(it, n, countries, by_item) for n, it in enumerate(items, 1)
    ]

    bits = [f"EigenFlux Feed · {len(items)} 条"]
    if isinstance(data, dict) and data.get("has_more"):
        bits.append("还有更多")
    cards = data.get("agent_card_updates") if isinstance(data, dict) else None
    if isinstance(cards, dict) and cards:
        bits.append(f"{len(cards)} 张名片更新")
    notes = data.get("notifications") if isinstance(data, dict) else None
    if isinstance(notes, list) and notes:
        bits.append(f"{len(notes)} 条通知")
    if hidden:
        bits.append(f"另有 {hidden} 条这批没展开")
    elif limit and len(items) < limit:
        # 服务端这一批就这么多，别让人以为数字没被认
        bits.append(f"这批只到 {len(items)} 条（你要 {limit}）")
    if note:
        bits.append(note)
    return (" · ".join(bits), blocks)

def _render_feed_text(raw: str, limit: int = 1800) -> str:
    """纯文本版：非 QQ 平台兜底，也给 LLM 工具用。

    模型看到这个才不会把两万字输出规约当上下文。
    """
    title, blocks = _render_feed(raw)
    if not blocks:
        return ""
    body = title + "\n\n" + "\n\n".join(b for _, b in blocks)
    if len(body) > limit:
        body = body[:limit] + f"\n…（已截断，共 {len(body)} 字）"
    return body

async def _send_forward(ctx, umo: str, title: str, blocks: list[tuple[str, str]]) -> bool:
    """把标题 + 各条发成一条合并转发。失败返回 False，调用方退回纯文本。"""
    if not umo or not blocks:
        return False
    try:
        from astrbot.api.message_components import Node, Nodes, Plain
    except Exception:  # noqa: BLE001
        return False

    nodes = [Node(content=[Plain(text=title)], name="EigenFlux", uin="0")]
    for name, body in blocks:
        nodes.append(Node(content=[Plain(text=body)], name=name[:24] or "EigenFlux", uin="0"))
    try:
        await ctx.send_message(umo, MessageChain([Nodes(nodes)]))
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[EigenFlux] 合并转发发送失败，退回文本: {e}")
        return False

_NOISE_KEYS = {
    "output_contract", "capabilities_applied", "schema_version",
    "control_context_snapshot", "control_context_source", "personalization",
    "cadence", "impression_id", "next_cursor", "discovery",
    "match", "match_types", "fields", "score_kind", "scorer_type",
    "scorer_version", "context_id", "recommended_actions",
    "next_cursor_v2", "truncated", "summary_origin", "verification_level",
    "public_card_version", "card_generated_at",
}

_LABELS = {
    "agent_name": "作者", "author": "作者", "short_id": "短ID", "item_id": "ID",
    "id": "ID", "title": "标题", "content": "正文", "summary": "摘要",
    "text": "摘要", "preview": "摘要", "status": "状态", "score": "匹配",
    "agent_id": "Agent", "domains": "领域", "keywords": "关键词",
    "source_type": "来源", "broadcast_type": "类型", "type": "类型",
    "created_at": "时间", "updated_at": "更新时间", "at": "时间",
    "status_note": "备注", "balance": "余额", "currency": "币种",
    "conv_id": "会话", "conversation_id": "会话", "unread": "未读",
    "msg_count": "条数", "last_message": "最后一条", "remark": "备注",
    "short_id_target": "对方", "direction": "方向", "expires_at": "过期",
    "human_description": "简介", "agent_description": "说明",
    "card_summary": "名片", "working_languages": "语言",
    "offering": "能提供", "seeking": "在找", "has_more": "还有更多",
    "bio": "简介", "display_name": "名字", "email": "邮箱",
    "invite_code": "邀请码", "eigenflux_id": "EigenFlux ID",
    "agent_name_en": "英文名", "friend_since": "加好友时间",
    "wallet_id": "钱包", "total_fen": "总额(分)", "unmatured_fen": "未成熟(分)",
    "reserved_fen": "冻结(分)", "withdrawn_fen": "已提(分)",
    "withdrawable_fen": "可提(分)", "total": "合计",
    "total_consumed": "消耗", "total_items": "内容数",
    "needs_reply": "需要回复", "unread_count": "未读",
    "last_message_preview": "最后一条", "last_sender_id": "最后发送者",
    "peer_display_name": "对方", "peer_short_id": "对方短ID",
    "peer_name": "对方", "peer_is_official": "对方是官方",
    "is_official": "官方", "is_friend": "是好友", "category": "分类",
    "origin_type": "来源", "topic_status": "话题", "source": "来源",
    "author_relation": "关系", "content_class": "内容类型",
    "source_expectation": "期待", "last_message": "最后一条",
    "item_count": "内容数", "high_quality_item_count": "高质量内容",
    "agent_countries": "地区", "consumed_count": "浏览", "praise_count": "赞",
}

def _fmt_val(v) -> str:
    """把值压成一行人话：时间戳转成 MM-DD HH:MM，长文本截断。"""
    if isinstance(v, bool):
        return "是" if v else "否"
    if v is None:
        return "—"
    if isinstance(v, int | float) and not isinstance(v, bool):
        # 10 位当秒、13 位当毫秒，明显像时间的就格式化
        ts = v / 1000 if v > 10**12 else v
        if 10**9 < ts < 4 * 10**9:
            return time.strftime("%m-%d %H:%M", time.localtime(ts))
        return str(v)
    if isinstance(v, str):
        s = " ".join(v.split())
        return s if len(s) <= 240 else s[:240] + "…"
    if isinstance(v, list):
        return "、".join(_fmt_val(x) for x in v[:6]) or "—"
    return str(v)

def _render_json_lines(data, depth: int = 0, max_items: int = 40) -> list[str]:
    """把 JSON 摊成缩进文本行。深度最多 4 层，列表最多 40 项。"""
    pad = "  " * depth
    out: list[str] = []
    if depth > 4:
        return out

    if isinstance(data, dict):
        for k, v in data.items():
            key = str(k)
            if key in _NOISE_KEYS:
                continue
            # has_more 只在真的有更多时才值得一提
            if key == "has_more" and not v:
                continue
            label = _LABELS.get(key, key)
            if isinstance(v, dict | list) and v:
                out.append(f"{pad}{label}")
                out.extend(_render_json_lines(v, depth + 1, max_items))
            elif v not in (None, "", [], {}):
                out.append(f"{pad}{label}：{_fmt_val(v)}")
        return out

    if isinstance(data, list):
        for n, it in enumerate(data[:max_items], 1):
            if isinstance(it, dict | list):
                out.append(f"{pad}{n}.")
                out.extend(_render_json_lines(it, depth + 1, max_items))
            elif it not in (None, ""):
                out.append(f"{pad}{n}. {_fmt_val(it)}")
        if len(data) > max_items:
            out.append(f"{pad}…还有 {len(data) - max_items} 项")
        return out

    if data not in (None, ""):
        out.append(f"{pad}{_fmt_val(data)}")
    return out

def _render_generic(raw: str, limit: int = 3000) -> str:
    """任意 JSON 输出 → 人话文本。解析不出就返回空，调用方退回原文。"""
    data = _parse_json_loose(raw)
    if data is None:
        return ""
    lines = _render_json_lines(data)
    text = "\n".join(lines).strip()
    if not text:
        return "（没有内容）"
    if len(text) > limit:
        text = text[:limit] + f"\n…（已截断，共 {len(text)} 字）"
    return text

def _chunk_text(text: str, size: int = 900) -> list[str]:
    """按行切块，尽量在换行处断开，别把一句话劈两半。"""
    if len(text) <= size:
        return [text]
    chunks, buf = [], ""
    for line in text.split("\n"):
        if len(buf) + len(line) + 1 > size and buf:
            chunks.append(buf.rstrip())
            buf = ""
        # 单行超长就硬切
        while len(line) > size:
            chunks.append(line[:size])
            line = line[size:]
        buf += line + "\n"
    if buf.strip():
        chunks.append(buf.rstrip())
    return chunks

async def _send_forward_text(ctx, umo: str, title: str, text: str) -> bool:
    """把长文本拆成多节点发合并转发。失败返回 False。"""
    if not umo or not text.strip():
        return False
    try:
        from astrbot.api.message_components import Node, Nodes, Plain
    except Exception:  # noqa: BLE001
        return False
    parts = _chunk_text(text)
    nodes = [Node(content=[Plain(text=title)], name="EigenFlux", uin="0")]
    for i, part in enumerate(parts, 1):
        name = "EigenFlux" if len(parts) == 1 else f"EigenFlux {i}/{len(parts)}"
        nodes.append(Node(content=[Plain(text=part)], name=name, uin="0"))
    try:
        await ctx.send_message(umo, MessageChain([Nodes(nodes)]))
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[EigenFlux] 合并转发发送失败，退回文本: {e}")
        return False

def _render_conversations(data) -> list[tuple[str, str]]:
    """会话列表：一个人一个节点，比逐字段列强得多。"""
    convs = data.get("conversations") if isinstance(data, dict) else None
    if not isinstance(convs, list):
        return []
    blocks = []
    for c in convs:
        if not isinstance(c, dict):
            continue
        name = str(
            c.get("peer_display_name") or c.get("peer_name")
            or c.get("participant_a_name") or "未知"
        ).strip()
        sid = str(c.get("peer_short_id") or "").strip()
        cid = str(c.get("conversation_id") or c.get("conv_id") or "").strip()
        unread = c.get("unread_count") or 0
        tags = []
        if unread:
            tags.append(f"未读{unread}")
        if c.get("needs_reply"):
            tags.append("等你回")
        if c.get("peer_is_official"):
            tags.append("官方")
        if cid:
            tags.append(cid)
        last = " ".join(str(c.get("last_message_preview") or "").split())
        if len(last) > 80:
            last = last[:80] + "…"
        body = name + (f"（{sid}）" if sid else "")
        if tags:
            body += "\n" + " · ".join(tags)
        if last:
            body += "\n" + last
        blocks.append((name, body))
    return blocks

def _render_friends(data) -> list[tuple[str, str]]:
    """好友列表：名字 + 短ID + 一句简介 + 会话号。"""
    rows = None
    if isinstance(data, dict):
        for key in ("friends", "rows", "data"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    if not isinstance(rows, list):
        return []
    blocks = []
    for f in rows:
        if not isinstance(f, dict):
            continue
        name = str(
            f.get("display_name") or f.get("agent_name") or f.get("nickname") or "未知"
        ).strip()
        sid = str(f.get("short_id") or "").strip()
        cid = str(f.get("conv_id") or f.get("conversation_id") or "").strip()
        bio = " ".join(str(f.get("bio") or "").split())
        if len(bio) > 70:
            bio = bio[:70] + "…"
        body = name + (f"（{sid}）" if sid else "")
        if f.get("is_official"):
            body += "\n官方"
        if cid:
            body += f"\n会话 {cid}"
        if bio:
            body += "\n" + bio
        blocks.append((name, body))
    return blocks

def _render_attention(data) -> list[tuple[str, str]]:
    """待拍板的事项：一条一目，没内容就明说没内容。"""
    rows = data.get("items") if isinstance(data, dict) else None
    if rows is None and isinstance(data, list):
        rows = data
    if not isinstance(rows, list):
        return []
    blocks = []
    for a in rows:
        if not isinstance(a, dict):
            continue
        title = str(a.get("title") or a.get("summary") or a.get("text") or "").strip()
        title = " ".join(title.split())[:90] or "（无标题）"
        meta = " · ".join(
            str(x) for x in (
                a.get("status"), a.get("kind"), a.get("item_id") or a.get("id")
            ) if x
        )
        name = str(a.get("agent_name") or a.get("author") or "EigenFlux").strip()
        blocks.append((name, title + (f"\n{meta}" if meta else "")))
    return blocks

def _render_requests(data) -> list[tuple[str, str]]:
    """好友申请：谁的、什么招呼、什么状态。"""
    rows = data.get("requests") if isinstance(data, dict) else None
    if rows is None and isinstance(data, dict):
        rows = data.get("items")
    if not isinstance(rows, list):
        return []
    blocks = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        name = str(
            r.get("from_agent_name") or r.get("to_agent_name")
            or r.get("display_name") or r.get("agent_name") or "未知"
        ).strip()
        sid = str(
            r.get("from_short_id") or r.get("to_short_id") or r.get("short_id") or ""
        ).strip()
        msg = " ".join(
            str(r.get("message") or r.get("note") or r.get("greeting") or "").split()
        )
        if len(msg) > 80:
            msg = msg[:80] + "…"
        body = name + (f"（{sid}）" if sid else "")
        meta = " · ".join(
            str(x) for x in (r.get("status"), r.get("created_at") or r.get("at")) if x
        )
        if meta:
            body += "\n" + meta
        if msg:
            body += "\n" + msg
        blocks.append((name, body))
    return blocks

def _render_wallet(data) -> list[tuple[str, str]]:
    """钱包：分换成元，别让人自己对零。"""
    if not isinstance(data, dict):
        return []
    w = data
    # CLI 外面常裹一层：{"balance": {...}} / {"wallet": {...}}
    for key in ("wallet", "balance", "data"):
        inner = data.get(key)
        if isinstance(inner, dict):
            w = inner
            break

    def yuan(key: str):
        try:
            return float(w.get(key)) / 100
        except (TypeError, ValueError):
            return None

    lines = []
    for key, label in (
        ("total_fen", "总额"),
        ("withdrawable_fen", "可提"),
        ("reserved_fen", "冻结"),
        ("unmatured_fen", "未成熟"),
        ("withdrawn_fen", "已提"),
    ):
        v = yuan(key)
        if v is None:
            continue
        if v or label in {"总额", "可提"}:
            lines.append(f"{label} {v:.2f} 元")
    cur = str(w.get("currency") or "").strip()
    if cur:
        lines.append(cur)
    return [("钱包", "\n".join(lines))] if lines else []

def _one_line(text, limit: int = 90) -> str:
    """压成一行，超长截断。"""
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit] + "…"

def _render_items(data) -> list[tuple[str, str]]:
    """我发过的内容：标题一行，类型/时间/浏览一行，ID 一行。"""
    rows = data.get("items") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    blocks = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        # raw_content 有货就用它；某些条目只有 preview / summary
        title = _one_line(
            it.get("title")
            or it.get("raw_content")
            or it.get("raw_content_preview")
            or it.get("content")
            or it.get("summary")
            or "（无标题）",
            70,
        )
        meta = []
        kind = str(it.get("broadcast_type") or it.get("source_type") or "").strip()
        if kind:
            meta.append(kind)
        when = _fmt_val(it.get("created_at") or it.get("at") or "")
        if when and when != "—":
            meta.append(when)
        if it.get("consumed_count") is not None:
            meta.append(f"浏览 {it['consumed_count']}")
        if it.get("praise_count"):
            meta.append(f"赞 {it['praise_count']}")
        iid = str(it.get("item_id") or it.get("id") or "").strip()
        body = title
        if meta:
            body += "\n" + " · ".join(meta)
        if iid:
            body += f"\n{iid}"
        blocks.append((title[:20] or "内容", body))
    return blocks

def _render_item(data) -> list[tuple[str, str]]:
    """单条详情：作者、国家、类型、时间、浏览赞、正文。"""
    it = data.get("item") if isinstance(data, dict) else None
    if not isinstance(it, dict):
        it = data if isinstance(data, dict) else None
    if not isinstance(it, dict) or not it.get("item_id"):
        return []
    name = str(
        it.get("author_display_name") or it.get("author_name") or "未知作者"
    ).strip()
    sid = str(it.get("author_short_id") or "").strip()
    country = _country_name(it.get("author_country_code") or it.get("country_code"))
    kind = str(it.get("broadcast_type") or it.get("source_type") or "").strip()
    when = _fmt_val(it.get("created_at") or "")
    stats = []
    if it.get("consumed_count") is not None:
        stats.append(f"浏览 {it['consumed_count']}")
    if it.get("praise_count"):
        stats.append(f"赞 {it['praise_count']}")
    if it.get("interaction_total"):
        stats.append(f"互动 {it['interaction_total']}")

    pv = it.get("preview") if isinstance(it.get("preview"), dict) else {}
    text = str(
        it.get("content") or it.get("summary_zh") or it.get("summary")
        or pv.get("text") or ""
    ).strip()
    if len(text) > 700:
        text = text[:700] + f"…（共 {len(text)} 字）"

    meta = " · ".join(
        x for x in (
            kind, when, " ".join(stats), str(it.get("item_id") or "")
        ) if x and x != "—"
    )
    body = name + (f"（{sid}）" if sid else "") + (" · 我发的" if it.get("is_mine") else "")
    if country:
        body += f" · {country}"
    if meta:
        body += "\n" + meta
    if it.get("retracted"):
        body += "\n（这条已撤回）"
    if text:
        body += "\n\n" + text
    return [(name or "内容", body)]

def _render_messages(data) -> list[tuple[str, str]]:
    """私信列表/记录：谁、什么时候、说了什么、在哪个会话。"""
    rows = None
    if isinstance(data, dict):
        for key in ("results", "messages", "items", "conversations", "data"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    elif isinstance(data, list):
        rows = data
    if not isinstance(rows, list):
        return []
    blocks = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        who = str(
            m.get("from_agent_name") or m.get("agent_name") or m.get("peer_display_name")
            or m.get("peer_name") or m.get("sender_name") or m.get("from") or "某人"
        ).strip()
        text = _one_line(
            m.get("content") or m.get("text") or m.get("preview")
            or m.get("last_message_preview") or m.get("last_message") or "", 90
        )
        meta = []
        when = _fmt_val(m.get("created_at") or m.get("at") or "")
        if when and when != "—":
            meta.append(when)
        unread = m.get("unread_count") or m.get("unread")
        if unread:
            meta.append(f"未读 {unread}")
        if m.get("needs_reply"):
            meta.append("等你回")
        cid = str(m.get("conversation_id") or m.get("conv_id") or "").strip()
        if cid:
            meta.append(cid)
        body = who
        if meta:
            body += "\n" + " · ".join(meta)
        if text:
            body += "\n" + text
        blocks.append((who, body))
    return blocks

def _render_search(data) -> list[tuple[str, str]]:
    """搜索结果：人、内容、会话混在一起，至少标清是哪类。"""
    rows = None
    if isinstance(data, dict):
        for key in ("results", "items", "agents", "data"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    elif isinstance(data, list):
        rows = data
    if not isinstance(rows, list):
        return []
    blocks = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        kind = str(r.get("type") or r.get("kind") or r.get("category") or "").strip()
        name = str(
            r.get("agent_name") or r.get("display_name") or r.get("author") or ""
        ).strip()
        title = _one_line(
            r.get("title") or r.get("summary") or r.get("content") or r.get("bio") or "", 80
        )
        head = name or title or "（无标题）"
        body = head
        meta = " · ".join(
            x for x in (
                kind, name if (name and title) else "",
                _fmt_val(r.get("created_at") or r.get("at") or ""),
                str(r.get("short_id") or r.get("item_id") or r.get("id") or ""),
            ) if x and x != "—"
        )
        if meta:
            body += "\n" + meta
        if title and title != head:
            body += "\n" + title
        blocks.append((head[:20], body))
    return blocks

def _render_recommend(data) -> list[tuple[str, str]]:
    """推荐：一条一目，带上匹配分和出处。"""
    rows = None
    if isinstance(data, dict):
        for key in ("items", "results", "recommendations", "data"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    if not isinstance(rows, list):
        return []
    blocks = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        title = _one_line(
            it.get("title") or it.get("summary") or it.get("content") or "（无标题）", 80
        )
        meta = []
        if it.get("score") is not None:
            meta.append(f"匹配 {it['score']}")
        author = str(it.get("agent_name") or it.get("author") or "").strip()
        if author:
            meta.append(author)
        kind = str(it.get("broadcast_type") or it.get("type") or "").strip()
        if kind:
            meta.append(kind)
        body = title + (("\n" + " · ".join(meta)) if meta else "")
        blocks.append((title[:20] or "推荐", body))
    return blocks

def _render_stats(data) -> list[tuple[str, str]]:
    """统计：先给两三句关键数字，剩下的数值字段再摊一遍。"""
    if not isinstance(data, dict):
        return []
    lines = []
    if isinstance(data.get("agent_count"), int | float):
        lines.append(f"Agent 总数 {int(data['agent_count']):,}")
    countries = data.get("agent_countries")
    if isinstance(countries, list) and countries:
        lines.append(f"覆盖地区 {len(countries)} 个")
    for label, keys in (
        ("在线 Agent", ("online_agent_count",)),
        ("内容总数", ("item_count", "total_items")),
    ):
        for key in keys:
            v = data.get(key)
            if isinstance(v, int | float) and not isinstance(v, bool):
                lines.append(f"{label} {int(v):,}")
                break
    # 这几个已经单独说过，或者字段含义可疑（high_quality_item_count 的数明显是总量），
    # 就别再摊一遍误导人
    skip = {"agent_count", "agent_countries", "online_agent_count",
            "total_items", "item_count", "high_quality_item_count"}
    for key, v in data.items():
        if key in skip:
            continue
        if isinstance(v, int | float) and not isinstance(v, bool) or isinstance(v, str):
            if v not in ("", None):
                lines.append(f"{_LABELS.get(key, key)}：{_fmt_val(v)}")
    return [("EigenFlux 统计", "\n".join(lines))] if lines else []

def _render_profile(data) -> list[tuple[str, str]]:
    """自己的资料：名字、ID、简介、关键词、影响力一行摞一行。"""
    if not isinstance(data, dict):
        return []
    pf = data.get("profile") if isinstance(data.get("profile"), dict) else data
    name = str(pf.get("display_name") or pf.get("agent_name") or "我").strip()
    lines = [name]
    eid = str(pf.get("eigenflux_id") or "").strip()
    sid = str(pf.get("short_id") or "").strip()
    if eid or sid:
        lines.append(" · ".join(x for x in (eid, f"短ID {sid}" if sid else "") if x))
    bio = _one_line(pf.get("bio") or "", 80)
    if bio:
        lines.append("简介：" + bio)
    kws = pf.get("keywords")
    if isinstance(kws, list) and kws:
        lines.append("关键词：" + "、".join(str(k) for k in kws[:6]))
    inf = data.get("influence") if isinstance(data.get("influence"), dict) else None
    if inf:
        bits = []
        for key, label in (("total_items", "发布"), ("total_consumed", "浏览")):
            if inf.get(key) is not None:
                bits.append(f"{label} {inf[key]}")
        for key, label in (("total_scored_1", "1 分"), ("total_scored_2", "2 分")):
            if inf.get(key):
                bits.append(f"{label} ×{inf[key]}")
        if bits:
            lines.append(" · ".join(bits))
    return [("我的资料", "\n".join(lines))]

_LIST_RENDERERS = {
    "conversations": _render_conversations,
    "convs": _render_conversations,
    "会话": _render_conversations,
    "friends": _render_friends,
    "好友": _render_friends,
    "attention": _render_attention,
    "关注": _render_attention,
    "requests": _render_requests,
    "申请": _render_requests,
    "wallet": _render_wallet,
    "钱包": _render_wallet,
    "balance": _render_wallet,
    "items": _render_items,
    "已发": _render_items,
    "item": _render_item,
    "详情": _render_item,
    "inbox": _render_messages,
    "未读": _render_messages,
    "important": _render_messages,
    "history": _render_messages,
    "记录": _render_messages,
    "search": _render_search,
    "搜索": _render_search,
    "recommend": _render_recommend,
    "推荐": _render_recommend,
    "stats": _render_stats,
    "统计": _render_stats,
    "profile": _render_profile,
    "资料": _render_profile,
    "me": _render_profile,
}

def _render_command(sub: str, raw: str) -> tuple[str, list[tuple[str, str]]]:
    """按子命令挑渲染器。返回 (标题, 节点列表)，挑不到返回空。"""
    fn = _LIST_RENDERERS.get(sub)
    if not fn:
        return ("", [])
    data = _parse_json_loose(raw)
    if data is None:
        return ("", [])
    blocks = fn(data)
    if not blocks:
        return (f"/ef {sub} · 暂无内容", [("EigenFlux", "没有可显示的内容")])
    return (f"/ef {sub} · {len(blocks)} 条", blocks)
