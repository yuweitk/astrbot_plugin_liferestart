from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

import aiohttp
from astrbot.api import logger
from astrbot.api.event import filter, AstrMessageEvent, MessageChain, MessageEventResult
from astrbot.api.event.filter import EventMessageType
from astrbot.api.star import Context, Star, register
from astrbot.api.message_components import ActionRow, Button, File, Image, Plain
from .core.Life import Life
from .core.Utils import parseCondition
from .image_hosting import (
    CosImageHosting,
    from_plugin_config,
    upload_with_fallback,
)

QQ_PLATFORMS = {"qq_official", "qq_official_webhook"}


def _is_qq_c2c(event) -> bool:
    """QQ 官方机器人 + 私聊场景：这种会话不允许 <@openid>"""
    try:
        if event.get_platform_name() not in QQ_PLATFORMS:
            return False
        raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
        return raw is not None and not getattr(raw, "group_openid", None)
    except Exception:
        return False


# 单个属性可分配的上限
# 单个属性可分配的上限：键盘容量是 5 行 × 5 个 = 25 个按钮，
# 而 0 也算一个按钮，所以最大数字是 24（0~24 正好 25 个）。
ATTR_MAX = 24

# 内部键 → 中文名（报错提示用，避免向玩家显示 STR 这类代号）
ATTR_CN = {"CHR": "颜值", "INT": "智力", "STR": "体质", "MNY": "家境"}

# 属性按钮的固定行分组（闭区间），行顺序即展示顺序。
# 第一行只有 0；其余每行 5 个：1-5 / 6-10 / 11-15 / 16-20。
ATTR_ROW_GROUPS = ((0, 0), (1, 5), (6, 10), (11, 15), (16, 20))


@register("liferestart", "AstrBot", "人生重开模拟器", "1.1.0")
class LifeRestartPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}
        self._hosting = CosImageHosting(
            from_plugin_config(self.config), tag="liferestart"
        )
        
        self.data_dir = os.path.join(os.path.dirname(__file__), "data")
        os.makedirs(self.data_dir, exist_ok=True)
        
        try:
            Life.load(self.data_dir)
        except Exception as e:
            raise

        self._sessions: dict[str, dict] = {}
        # 本插件自己生成的临时图片，发完就删，否则 /tmp 会一直堆积
        self._temp_files: set[str] = set()
        self._origin_msg_ids: dict[str, str] = {}
        self._origin_names: dict[str, str] = {}
        self._achievements: dict[str, dict] = {}
        try:
            with open(os.path.join(self.data_dir, "achievement.json"), encoding="utf8") as fp:
                self._achievements = json.load(fp)
        except Exception:
            self._achievements = {}

    def genp(self, prop: int) -> dict:
        """生成属性值
        
        Args:
            prop (int): 总属性点数
            
        Returns:
            dict: 分配后的属性值字典
        """
        ps = []
        tmp = prop
        while True:
            for i in range(0, 4):
                if i == 3:
                    ps.append(tmp)
                else:
                    if tmp >= 10:
                        ps.append(random.randint(0, 10))
                    else:
                        ps.append(random.randint(0, tmp))
                tmp -= ps[-1]
            if ps[3] < 10:
                break
            else:
                tmp = prop
                ps.clear()
        return {
            'CHR': ps[0],  # 颜值
            'INT': ps[1],  # 智力
            'STR': ps[2],  # 体质
            'MNY': ps[3]   # 家境
        }

    @filter.command("人生重开帮助", alias=['重开帮助'])
    async def help(self, event: AstrMessageEvent):
        """显示人生重开模拟器帮助信息"""
        help_text = """人生重开模拟器使用帮助
================================

【基础指令】
--------------------------------
• /人生重来：选择「随缘一程」或「亲自落笔」
• /重开：开始新的人生（简写）
• 随缘一程：直接随机生成完整人生长图
• 亲自落笔：选 3 个天赋，分配 20 点，再走完一生

【注意事项】
--------------------------------
1. 每次重开都会随机生成不同的天赋和属性
2. 属性包括：颜值、智力、体质、家境
3. 游戏过程会显示人生重要事件
4. 最后会生成人生总结报告

祝你玩得开心！
================================"""
        url = await self.text_to_image(help_text)
        yield event.image_result(url)

    # ── 互动模式 ──

    def _session_key(self, event: AstrMessageEvent) -> str:
        base = str(getattr(event, "unified_msg_origin", "") or f"{event.get_sender_id()}:{getattr(getattr(event, 'message_obj', None), 'group_id', '')}")
        return f"{base}:{event.get_sender_id()}"

    # 会话/昵称缓存上限：长期运行不清理会缓慢吃内存
    CACHE_LIMIT = 300

    def _prune_caches(self) -> None:
        """只保留最近的若干局，优先淘汰已结束/非运行中的会话。"""
        while len(self._sessions) > self.CACHE_LIMIT:
            victim = None
            for key, state in self._sessions.items():
                if isinstance(state, dict) and state.get("running"):
                    continue
                victim = key
                break
            if victim is None:
                break
            self._sessions.pop(victim, None)
        for store in (self._origin_names, self._origin_msg_ids):
            while len(store) > self.CACHE_LIMIT:
                store.pop(next(iter(store)), None)

    @staticmethod
    def _button(label: str, button_id: str, data: dict, style=None):
        return Button(
            id=button_id,
            label=label,
            action=Button.CallbackAction(data=data),
            style=style or Button.Style.DEFAULT,
        )

    @staticmethod
    def _mention(event: AstrMessageEvent) -> str:
        """群聊里 @ 一下发起人；私聊（C2C）不能带 at，否则 QQ 直接报错。

        实测报错：botpy.errors.ServerError: C2C消息不支持qqbot-at-user
        """
        try:
            if _is_qq_c2c(event):
                return ""
            return f"<@{event.get_sender_id()}>"
        except Exception:
            return ""

    async def _send_card(self, event: AstrMessageEvent, text: str, rows=None) -> None:
        mention = self._mention(event)
        if mention and mention not in text:
            text = f"{mention}\n{text}"
        # 按钮用法提示：QQ 官方有真按钮，其它平台只能打字，提示语必须区分
        if rows:
            if event.get_platform_name() in QQ_PLATFORMS:
                text = f"{text}\n\n> 💡 直接**点击下方按钮**操作即可；按钮失效时回复对应文字"
            else:
                text = f"{text}\n\n> 💡 当前平台不支持按钮，请**回复对应文字**操作"
        chain = MessageChain(chain=[Plain(text)] + list(rows or []))
        chain.use_markdown(True)
        try:
            await event.send(chain)
        except Exception:
            await event.send(MessageChain([Plain(text)]))

    @staticmethod
    def _media_route(method: str, path: str, **params: Any) -> Any:
        from botpy.http import Route

        class MediaRoute(Route):
            DOMAIN = "api.bot.qq.com"

        return MediaRoute(method, path, **params)

    def _bot_api(self, event: AstrMessageEvent) -> Any:
        bot = getattr(event, "bot", None)
        api = getattr(bot, "api", None)
        if api is None:
            raise RuntimeError("QQ 官方 Bot API 未就绪")
        return api

    async def _upload_image(
        self, event: AstrMessageEvent, img_path: str
    ) -> tuple[str, str]:
        """QQ 临时素材优先；满额/失败时回退 COS 签名 URL（可在插件配置里关）"""
        data = Path(img_path).read_bytes()
        suffix = Path(img_path).suffix.lower() or ".jpg"

        async def _qq() -> tuple[str, str]:
            return await self._upload_qq_image(event, img_path)

        return await upload_with_fallback(
            self._hosting, _qq, data, suffix, tag="liferestart"
        )

    async def _upload_qq_image(self, event: AstrMessageEvent, img_path: str) -> tuple[str, str]:
        data = Path(img_path).read_bytes()
        if len(data) > 10 * 1024 * 1024:
            raise RuntimeError("图片超过 10MB")
        suffix = Path(img_path).suffix.lower()
        content_type = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(suffix)
        if content_type is None:
            raise RuntimeError(f"不支持的图片格式：{suffix}")
        http = self._bot_api(event)._http
        md5 = hashlib.md5(data).hexdigest()
        prepare = await http.request(
            self._media_route("POST", "/v2/media-images/prepare"),
            json={
                "file_name": Path(img_path).name,
                "file_size": len(data),
                "content_type": content_type,
                "md5": md5,
                "sha1": hashlib.sha1(data).hexdigest(),
            },
        )
        timeout = aiohttp.ClientTimeout(total=60)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.put(
                prepare["presigned_url"],
                data=data,
                headers={"Content-Type": content_type},
            ) as response:
                if response.status >= 300:
                    raise RuntimeError(f"图片上传失败：HTTP {response.status}")
                etag = str(response.headers.get("ETag") or "").strip('"') or md5
        done = await http.request(
            self._media_route("POST", "/v2/media-images/complete"),
            json={"upload_id": prepare["upload_id"], "md5": etag},
        )
        return str(done["url"]), str(done.get("image_id") or "")

    async def _delete_image(self, event: AstrMessageEvent, image_id: str) -> None:
        """发送后删除临时素材，避免占满 QQ 素材库 100 张上限。"""
        if not image_id:
            return
        try:
            await self._bot_api(event)._http.request(
                self._media_route(
                    "DELETE",
                    "/v2/media-images/{image_id}/delete",
                    image_id=image_id,
                )
            )
        except Exception as exc:
            logger.warning(f"[人生重来] 临时素材 {image_id} 清理失败：{exc}")

    def _raw_keyboard(self, rows: list[list[dict]]) -> dict:
        from astrbot.core.platform.button_interaction import encode_button_callback

        out_rows = []
        for row in rows:
            buttons = []
            for item in row:
                button_id = str(item.get("id") or "lr")
                token = encode_button_callback(button_id, item.get("data") or {})
                buttons.append({
                    "id": button_id,
                    "render_data": {
                        "label": str(item.get("label") or "")[:20],
                        "visited_label": str(item.get("label") or "")[:20],
                        "style": int(item.get("style", 0)),
                    },
                    "action": {"type": 1, "data": token, "permission": {"type": 2}},
                })
            if buttons:
                out_rows.append({"buttons": buttons})
        return {"content": {"rows": out_rows}}

    async def _post_with_fallback(self, send_func: Any, **payload: Any) -> None:
        try:
            await send_func(**payload)
            return
        except Exception as exc:
            text = str(exc)
            retryable = (
                "40034027" in text
                or "不能回复消息" in text
                or "msg_id" in text
                or "事件不能回复" in text
            )
            if not retryable:
                raise
            logger.warning(f"[人生重来] 被动回复被拒（{text[:80]}），降级为主动消息重试")
        retry_payload = dict(payload)
        retry_payload.pop("event_id", None)
        retry_payload.pop("msg_id", None)
        retry_payload["msg_seq"] = random.randint(1, 10000)
        await send_func(**retry_payload)

    async def _send_markdown_one(
        self,
        event: AstrMessageEvent,
        content: str,
        buttons: list[list[dict]] | None = None,
        fallback_image: str = "",
        fallback_text: str = "",
        reply_msg_id: str = "",
    ) -> None:
        raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
        if raw is None:
            raise RuntimeError("无法读取 QQ 消息上下文")
        api = self._bot_api(event)
        group_openid = getattr(raw, "group_openid", None)
        author = getattr(raw, "author", None)
        user_openid = getattr(raw, "user_openid", None) or getattr(author, "user_openid", None)
        payload: dict[str, Any] = {
            "markdown": {"content": content, "force_verify_image_resource": True},
            "msg_type": 2,
            "msg_seq": random.randint(1, 10000),
        }
        message_id = str(getattr(getattr(event, "message_obj", None), "message_id", None) or getattr(raw, "id", None) or "")
        event_id = str(getattr(raw, "event_id", None) or "")
        if not hasattr(self, "_reply_counts"):
            self._reply_counts: dict[str, int] = {}
        reply_key = event_id or message_id
        passive_left = bool(reply_key) and self._reply_counts.get(reply_key, 0) < 5
        if reply_msg_id:
            payload["msg_id"] = reply_msg_id
        elif passive_left:
            if event_id and getattr(event, "is_button_interaction", lambda: False)():
                payload["event_id"] = event_id
            elif message_id:
                payload["msg_id"] = message_id
        if buttons:
            keyboard = self._raw_keyboard(buttons)
            if keyboard.get("content", {}).get("rows"):
                payload["keyboard"] = keyboard
        try:
            if group_openid:
                await self._post_with_fallback(api.post_group_message, group_openid=group_openid, **payload)
            elif user_openid:
                await self._post_with_fallback(api.post_c2c_message, openid=user_openid, **payload)
            else:
                raise RuntimeError("无法识别 QQ 会话场景")
            if passive_left and reply_key:
                self._reply_counts[reply_key] = self._reply_counts.get(reply_key, 0) + 1
                # 只保留最近 200 条计数，避免长期运行后无限膨胀
                if len(self._reply_counts) > 200:
                    for old_key in list(self._reply_counts)[:100]:
                        self._reply_counts.pop(old_key, None)
        except Exception:
            raise
        try:
            event._has_send_oper = True
        except Exception:
            pass

    async def _send_mode_card(self, event: AstrMessageEvent) -> None:
        name = event.get_sender_name() or "你"
        text = (
            "## 人生重来\n\n"
            f"**玩家：{name}**\n\n"
            "**这一世，想怎么开始？**\n\n"
            "- `随缘一程`：直接随机生成完整人生长图\n"
            "- `亲自落笔`：挑选天赋、分配 20 点，再走完一生"
        )
        rows = [ActionRow(buttons=[
            self._button("随缘一程", "lr_direct", {"lr": "direct"}, Button.Style.PRIMARY),
            self._button("亲自落笔", "lr_start", {"lr": "start"}, Button.Style.SUCCESS),
        ])]
        await self._send_card(event, text, rows)

    def _new_life(self):
        life = Life()

        def _pick(talents):
            # 只从「与已选天赋不互斥」的候选里挑；
            # 原实现随机直选，撞上互斥就直接 return False，
            # 导致「随缘一程」约 5% 概率报“初始化人生失败”。
            chosen = life.talent.talents
            safe = [t for t in talents if not any(t.isExclusiveWith(c) for c in chosen)]
            return random.choice(safe or talents).id

        life.setTalentHandler(_pick)
        life.setPropertyhandler(self.genp)
        return life

    def _compress_image(self, path: str, limit: int = 4_500_000) -> str:
        """QQ 官机图片上传有大小限制；超限时压缩成长图 JPEG。"""
        try:
            if not path or not os.path.isfile(path) or os.path.getsize(path) <= limit:
                return path
            from PIL import Image as PILImage

            image = PILImage.open(path)
            widths = (1400, 1200, 1000, 800) if image.width >= 1200 else (700, 600, 500)
            for width in widths:
                if width > image.width:
                    width = image.width
                height = max(1, int(image.height * width / image.width))
                resized = image.resize((width, height), PILImage.LANCZOS)
                for quality in (70, 60, 50):
                    fd, out = tempfile.mkstemp(suffix=".jpg")
                    os.close(fd)
                    resized.save(out, quality=quality, optimize=True)
                    self._temp_files.add(out)
                    if os.path.getsize(out) <= limit:
                        return out
            return path
        except Exception:
            return path

    async def _direct_image(self, event: AstrMessageEvent) -> None:
        """随机一局，仍然发同一条「长图 + Markdown + 按钮」消息。"""
        key = self._session_key(event)
        old = self._sessions.get(key) or {}
        if old.get("running"):
            return
        self._sessions[key] = {"running": True}
        try:
            life = None
            for _ in range(3):
                candidate = self._new_life()
                if candidate.choose():
                    life = candidate
                    break
            if life is None:
                await event.send(MessageChain([Plain("初始化人生失败，请稍后再试")]))
                return
            # 随机模式同样要快照开局属性，否则「基础属性」会显示寿终数值
            base_props = {
                "CHR": life.property.CHR,
                "INT": life.property.INT,
                "STR": life.property.STR,
                "MNY": life.property.MNY,
            }
            state = {
                "life": life,
                "base_props": base_props,
                "events": list(life.run()),
                "selected": list(life.talent.talents),
                "stage": "done",
                "name": self._origin_names.get(key) or event.get_sender_name() or "你",
                "owner_id": str(event.get_sender_id()),
                "gid": uuid.uuid4().hex[:8],
                "origin_msg_id": self._origin_msg_ids.get(key, ""),
            }
            self._sessions[key] = state
            self._prune_caches()
            await self._send_life_result(event, state)
        except Exception as e:
            await event.send(MessageChain([Plain(f"发生错误：{e}")]))
        finally:
            sess = self._sessions.get(key)
            if isinstance(sess, dict):
                sess["running"] = False

    async def _start_interactive(self, event: AstrMessageEvent) -> None:
        life = self._new_life()
        candidates = list(life.talent.genTalents(10))
        key = self._session_key(event)
        self._sessions[key] = {
            "life": life,
            "candidates": candidates,
            "selected": [],
            "alloc": {"CHR": 0, "INT": 0, "STR": 0, "MNY": 0},
            "alloc_index": 0,
            "stage": "talent",
            "name": self._origin_names.get(key) or event.get_sender_name() or "你",
            "owner_id": str(event.get_sender_id()),
            "gid": uuid.uuid4().hex[:8],
            "origin_msg_id": self._origin_msg_ids.get(key, ""),
        }
        self._prune_caches()
        await self._send_talent_card(event)

    async def _send_talent_card(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            await event.send(MessageChain([Plain("这一局已经结束，请重新发送「人生重来」。")]))
            return
        selected = state["selected"]
        name = state.get("name") or "你"
        lines = ["## 选择天赋", "", f"**玩家：{name}**", "请选择 **3** 个天赋。一次回复三个数字，例如：`0 3 7`；点错可直接再发三个数字覆盖。", ""]
        for i, t in enumerate(state["candidates"]):
            mark = "✅" if t.id in selected else "▫️"
            lines.append(f"{mark} **{i}. {t.name}**  \n　{t.desc}")
        lines.append("")
        lines.append(f"已选 **{len(selected)}/3**")
        if selected:
            lines.append("已选：" + "、".join(t.name for t in state["selected"]))
        rows = []
        buttons = []
        for i, t in enumerate(state["candidates"]):
            buttons.append(self._button(str(i), f"lr_t_{i}", {"lr": "talent", "idx": i, "g": state["gid"]}, Button.Style.PRIMARY if t.id in selected else Button.Style.DEFAULT))
            if len(buttons) == 5:
                rows.append(ActionRow(buttons=buttons))
                buttons = []
        if buttons:
            rows.append(ActionRow(buttons=buttons))
        await self._send_card(event, "\n".join(lines), rows)

    def _toggle_talent(self, state: dict, idx: int) -> tuple[bool, str]:
        if idx < 0 or idx >= len(state["candidates"]):
            return False, "天赋序号超出范围。"
        candidate = state["candidates"][idx]
        tid = candidate.id
        life = state["life"]
        selected = state["selected"]
        if candidate in selected:
            selected.remove(candidate)
            life.talent.talents = [t for t in life.talent.talents if t.id != tid]
            return True, ""
        if len(selected) >= 3:
            return False, "已经选满 3 个天赋了；再选一次已选天赋可以取消。"
        if any(candidate.isExclusiveWith(t) for t in selected):
            return False, f"「{candidate.name}」和已选天赋互斥，换一个吧。"
        selected.append(candidate)
        life.talent.addTalent(candidate)
        return True, ""

    def _replace_talents(self, state: dict, indices: list[int]) -> tuple[bool, str]:
        if len(indices) != 3:
            return False, "请一次回复三个不同的天赋序号，例如：`0 3 7`。"
        if len(set(indices)) != 3:
            return False, "三个天赋序号不能重复。"
        chosen = []
        for idx in indices:
            if idx < 0 or idx >= len(state["candidates"]):
                return False, f"天赋序号 {idx} 超出范围。"
            candidate = state["candidates"][idx]
            if any(candidate.isExclusiveWith(t) for t in chosen):
                return False, f"「{candidate.name}」和已选天赋互斥。"
            chosen.append(candidate)
        state["selected"] = chosen
        state["life"].talent.talents = list(chosen)
        return True, ""

    async def _on_talent(self, event: AstrMessageEvent, idx: int, notify: bool = True) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            await event.send(MessageChain([Plain("这一局已经结束，请重新发送「人生重来」。")]))
            return
        # 已经进入分配属性/确认阶段时，旧天赋卡上的按钮应失效，
        # 否则会把已选天赋改少，但阶段仍停在 alloc，出现状态错乱。
        if str(state.get("stage") or "") != "talent":
            return
        ok, msg = self._toggle_talent(state, idx)
        if not ok:
            await event.send(MessageChain([Plain(msg)]))
            return
        if len(state["selected"]) == 3:
            await self._begin_alloc(event)
        elif notify:
            await self._send_talent_card(event)

    @staticmethod
    def _talent_point_bonus(life) -> tuple[int, list[tuple[str, int]]]:
        """汇总天赋对「可分配点数」的影响。

        只有带 status 字段的天赋会加减可分配点数（184 个里仅 10 个），
        其余天赋的 effect 是直接改初始属性，跟点数无关，不能混在一起说。
        返回 (加成总和, [(天赋名, 加成), ...])，只含 status != 0 的。
        """
        items: list[tuple[str, int]] = []
        for talent in getattr(getattr(life, "talent", None), "talents", []) or []:
            try:
                status = int(getattr(talent, "status", 0) or 0)
            except (TypeError, ValueError):
                status = 0
            if status != 0:
                items.append((str(getattr(talent, "name", "") or "未名天赋"), status))
        return sum(value for _, value in items), items

    async def _begin_alloc(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        state["life"].talent.updateTalentProp()
        state["alloc"] = {"CHR": 0, "INT": 0, "STR": 0, "MNY": 0}
        state["alloc_index"] = 0
        state["stage"] = "alloc"
        await self._send_alloc_card(event)

    async def _send_alloc_card(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        life = state["life"]
        alloc = state["alloc"]
        total = life.property.total
        used = sum(alloc.values())
        left = total - used
        idx = int(state.get("alloc_index", 0))
        name = state.get("name") or "你"
        labels = [("CHR", "颜值"), ("INT", "智力"), ("STR", "体质"), ("MNY", "家境")]

        # 总点数为 0：多半是选了「急了急了」这类扣光点数的天赋。
        # 逐个点四次 0 没有意义，直接把四项都置 0 并跳到确认卡。
        if total <= 0 and used == 0:
            for key, _label in labels:
                alloc[key] = 0
            state["alloc_index"] = len(labels)
            await self._send_alloc_zero_card(event)
            return
        if idx >= len(labels):
            if used == total:
                await self._send_confirm_card(event)
            return
        key, label = labels[idx]
        rest = len(labels) - idx - 1
        min_value = max(0, left - ATTR_MAX * rest)
        max_value = min(ATTR_MAX, left)
        # 示例：把剩余点数平均分给剩下几项，让玩家直观看到"怎么点"
        _rest_n = len(labels) - idx
        _base = left // _rest_n if _rest_n else 0
        example = " → ".join(
            str(_base + (1 if i < left % _rest_n else 0)) for i in range(_rest_n)
        )

        # 把「天赋加成」写成明细，玩家才知道点数为什么变少/变多
        base_total = getattr(life.property, "BASE_TOTAL", 20)
        bonus, bonus_items = self._talent_point_bonus(life)
        if bonus_items:
            detail = "、".join(
                f"{talent_name} {value:+d}" for talent_name, value in bonus_items
            )
            bonus_note = f"（基础 {base_total} · 天赋加成 {bonus:+d}：{detail}）"
        else:
            bonus_note = f"（基础 {base_total}，本局天赋不加不减）"

        lines = [
            "## 分配属性",
            "",
            f"**玩家：{name}**",
            f"**可分配：{total} 点**{bonus_note}",
            f"**剩余：{left} 点**",
            "",
            f"- 颜值：{alloc['CHR']}",
            f"- 智力：{alloc['INT']}",
            f"- 体质：{alloc['STR']}",
            f"- 家境：{alloc['MNY']}",
            "",
            "**就在这张卡上连点 4 次数字**，依次是："
            "第 1 下→颜值，第 2 下→智力，第 3 下→体质，第 4 下→家境。",
            "点 `0` 表示这一项不加。中途不会有新消息，点满 4 下才进入确认。",
        ]
        # 单组按钮：0 ~ 当前可分配上限，每行 5 个。
        # 连点 4 次由 alloc_index 依次推进四项，全程不发新消息。
        rows: list[ActionRow] = []
        step_buttons = [
            self._button(
                str(v),
                f"lr_av_{v}",
                {"lr": "alloc", "v": v, "g": state["gid"]},
                Button.Style.PRIMARY if v == 0 else Button.Style.DEFAULT,
            )
            for v in range(0, max_value + 1)
        ]
        for i in range(0, len(step_buttons), 5):
            rows.append(ActionRow(buttons=step_buttons[i:i + 5]))
        await self._send_card(event, "\n".join(lines), rows)

    async def _send_alloc_zero_card(self, event: AstrMessageEvent) -> None:
        """总点数为 0 时的说明卡。

        典型场景：玩家选了「急了急了」（初始可用点 -20），
        四项属性只能全为 0。与其让玩家连点四次 0，不如直接说明并进入确认。
        """
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        life = state["life"]
        name = state.get("name") or "你"
        base_total = getattr(life.property, "BASE_TOTAL", 20)
        bonus, bonus_items = self._talent_point_bonus(life)

        reason = ""
        for talent_name, value in bonus_items:
            if value <= 0 and base_total + bonus <= 0:
                reason = talent_name
                break
        if not reason and bonus_items:
            reason = bonus_items[0][0]

        detail = "、".join(f"{n} {v:+d}" for n, v in bonus_items) or "无"
        lines = [
            "## 分配属性",
            "",
            f"**玩家：{name}**",
            f"**可分配：{life.property.total} 点**（基础 {base_total} · 天赋加成 {bonus:+d}：{detail}）",
            "",
        ]
        if reason:
            lines.append(f"> ⚠️ 你选择的 **{reason}** 扣光了全部初始属性点，这一世四项属性均为 0。")
        else:
            lines.append("> ⚠️ 本局可分配点数为 0，四项属性均为 0。")
        lines += [
            "",
            "- 颜值：0",
            "- 智力：0",
            "- 体质：0",
            "- 家境：0",
            "",
            "属性为 0 时，这一世会明显更艰难。可以直接开始，也可以回去换一组天赋。",
        ]
        rows = [
            ActionRow(buttons=[
                self._button("就这样开始", "lr_begin", {"lr": "begin", "g": state["gid"]}, Button.Style.SUCCESS),
                self._button("重选天赋", "lr_retalent", {"lr": "retalent", "g": state["gid"]}),
            ]),
        ]
        state["stage"] = "confirm"
        await self._send_card(event, "\n".join(lines), rows)

    def _apply_alloc_value(self, state: dict, value: int) -> tuple[bool, str]:
        labels = ["CHR", "INT", "STR", "MNY"]
        idx = int(state.get("alloc_index", 0))
        if idx >= len(labels):
            return False, "属性点已经分配完了。"
        key = labels[idx]
        alloc = state["alloc"]
        total = state["life"].property.total
        left = total - sum(alloc.values())
        rest = len(labels) - idx - 1
        min_value = max(0, left - ATTR_MAX * rest)
        max_value = min(ATTR_MAX, left)
        if total <= 0:
            return False, "本局可用点数为 0，四项只能全为 0。"
        if value < min_value or value > max_value:
            return False, f"当前 {ATTR_CN.get(labels[idx], labels[idx])} 只能选 {min_value}~{max_value}。"
        alloc[key] = value
        state["alloc_index"] = idx + 1
        return True, ""

    def _apply_alloc_values(self, state: dict, values: list[int], reset: bool = False) -> tuple[bool, str]:
        labels = ["CHR", "INT", "STR", "MNY"]
        alloc = {"CHR": 0, "INT": 0, "STR": 0, "MNY": 0} if reset else dict(state["alloc"])
        idx = 0 if reset else int(state.get("alloc_index", 0))
        total = state["life"].property.total
        for value in values:
            if idx >= len(labels):
                break
            key = labels[idx]
            left = total - sum(alloc.values())
            rest = len(labels) - idx - 1
            min_value = max(0, left - ATTR_MAX * rest)
            max_value = min(ATTR_MAX, left)
            if total <= 0:
                return False, "本局可用点数为 0，四项只能全为 0。"
            if value < min_value or value > max_value:
                return False, f"{ATTR_CN.get(labels[idx], labels[idx])} 只能选 {min_value}~{max_value}。"
            alloc[key] = value
            idx += 1
        state["alloc"] = alloc
        state["alloc_index"] = idx
        return True, ""

    def _set_alloc_attr(self, state: dict, attr: str, value: int) -> tuple[bool, str]:
        """直接设置某一项属性（四项各自独立，点完才推进）。"""
        labels = ["CHR", "INT", "STR", "MNY"]
        if attr not in labels:
            return False, "没有这个属性。"
        alloc = dict(state["alloc"])
        total = state["life"].property.total
        # 其余三项已占用的点数保持不变，只替换当前这一项
        others = sum(v for k, v in alloc.items() if k != attr)
        value = max(0, min(int(value), ATTR_MAX, total - others))
        alloc[attr] = value
        state["alloc"] = alloc
        # 记录哪些项已经点过（0 也是合法选择）
        done = set(state.get("alloc_done") or [])
        done.add(attr)
        state["alloc_done"] = done
        # 四项都点过，才算分配完成
        state["alloc_index"] = 4 if len(done) >= 4 else len(done)
        return True, ""

    async def _on_alloc_value(self, event: AstrMessageEvent, value: int) -> None:
        """连点分配：正常点击不发消息；点满 4 下才出确认卡；点数超出则报错提示。"""
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        ok, msg = self._apply_alloc_value(state, value)
        if not ok:
            await event.send(MessageChain([Plain(msg)]))
            return
        if int(state.get("alloc_index", 0)) >= 4:
            await self._send_confirm_card(event)

    async def _on_alloc_attr(self, event: AstrMessageEvent, attr: str, value: int) -> None:
        """点某一行的按钮：只更新该项，不发新消息；四项齐了才发确认卡。"""
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        ok, msg = self._set_alloc_attr(state, attr, value)
        if not ok:
            await event.send(MessageChain([Plain(msg)]))
            return
        # 关键：中途不发送任何消息，避免连续刷屏；四项齐了才出确认卡
        if len(state.get("alloc_done") or []) >= 4:
            await self._send_confirm_card(event)

    async def _send_confirm_card(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        state["stage"] = "confirm"
        life = state["life"]
        alloc = state["alloc"]
        p = life.property
        name = state.get("name") or "你"

        base_total = getattr(p, "BASE_TOTAL", 20)
        bonus, bonus_items = self._talent_point_bonus(life)
        if bonus_items:
            detail = "、".join(f"{n} {v:+d}" for n, v in bonus_items)
            confirm_bonus_note = f"（基础 {base_total} · 天赋加成 {bonus:+d}：{detail}）"
        else:
            confirm_bonus_note = f"（基础 {base_total}，本局天赋不加不减）"

        text = (
            "## 确认这一世\n\n"
            f"**玩家：{name}**\n\n"
            "**天赋**\n"
            + "、".join(t.name for t in state["selected"])
            + "\n\n**属性**\n"
            + f"颜值 **{alloc['CHR']}**　智力 **{alloc['INT']}**　体质 **{alloc['STR']}**　家境 **{alloc['MNY']}**\n\n"
            + f"总点数：**{p.total}**{confirm_bonus_note}\n\n"
            + ("⚠️ 没有可分配的初始属性点，四项属性均为 0。\n\n" if p.total <= 0 else "")
            + "确认后开始这一世；点错可以重选天赋或重分属性。"
        )
        rows = [
            ActionRow(buttons=[
                self._button("确认转生", "lr_begin", {"lr": "begin", "g": state["gid"]}, Button.Style.SUCCESS),
                self._button("重选天赋", "lr_retalent", {"lr": "retalent", "g": state["gid"]}),
                self._button("重分属性", "lr_realloc", {"lr": "realloc", "g": state["gid"]}),
            ]),
        ]
        await self._send_card(event, text, rows)

    async def _build_life_image(self, state: dict) -> str:
        rows = state.get("events") or []
        if len(rows) <= 120:
            path = await self.text_to_image(self._format_life(state), return_url=False)
            return self._compress_image(path)
        return await self._render_life_columns(state)

    async def _send_life_result(self, event: AstrMessageEvent, state: dict) -> None:
        life = state["life"]
        image_id = ""
        try:
            image_path = await self._build_life_image(state)
            image_url, image_id = await self._upload_image(event, image_path)
            img_w = img_h = 0
            try:
                from PIL import Image as PILImage

                with PILImage.open(image_path) as raw:
                    img_w, img_h = raw.size
            except Exception:
                pass
            logger.info(f"[人生重来] 图片已上传：{image_url[:36]}… {img_w}x{img_h}")
            md_image = f"![人生轨迹 #{img_w}px #{img_h}px]({image_url})"
            mention_id = str(state.get("owner_id") or event.get_sender_id() or "")
            mention = f"<@{mention_id}>" if (mention_id and not _is_qq_c2c(event)) else ""
            content = (
                f"{mention}\n\n"
                f"## {state.get('name', '你')} 的人生已落幕\n\n"
                f"{md_image}\n\n"
                f"**天赋**：{'、'.join(t.name for t in life.talent.talents)}\n\n"
                f"{life.property.gensummary()}"
            )
            buttons = [
                [
                    {"id": "lr_stats", "label": "查看统计", "data": {"lr": "stats"}, "style": 0},
                    {"id": "lr_achv", "label": "查看成就", "data": {"lr": "achv"}, "style": 0},
                ],
                [
                    {"id": "lr_restart", "label": "再次重开", "data": {"lr": "restart"}, "style": 4},
                    {"id": "lr_direct", "label": "随缘一程", "data": {"lr": "direct"}, "style": 0},
                ],
            ]
            await self._send_markdown_one(
                event,
                content,
                buttons,
                reply_msg_id=str(state.get("origin_msg_id") or ""),
            )
            if image_id:
                asyncio.create_task(self._delete_image(event, image_id))
        except Exception as exc:
            if image_id:
                asyncio.create_task(self._delete_image(event, image_id))
            logger.error(f"[人生重来] 最终图文消息发送失败：{exc}")
        finally:
            # 图片已经上传到 QQ 素材/COS，本地临时文件可以删了
            for path in list(self._temp_files):
                try:
                    if os.path.isfile(path) and path.startswith(tempfile.gettempdir()):
                        os.remove(path)
                except OSError:
                    pass
                self._temp_files.discard(path)

    async def _run_life(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state or state.get("running"):
            return
        if state.get("stage") != "confirm":
            return
        alloc = state["alloc"]
        life = state["life"]
        if sum(alloc.values()) != life.property.total:
            await event.send(MessageChain([Plain("属性点还没分配完，请重新来一局。")]))
            return
        state["running"] = True
        try:
            life.property.apply(alloc)
            # 快照：这一世开局（分配后）的真实属性。
            # 之后 life.run() 里的事件/天赋会持续改写 property，
            # 若直接读 property 渲染“基础属性”，显示的会是寿终时的数值。
            state["base_props"] = {
                "CHR": life.property.CHR,
                "INT": life.property.INT,
                "STR": life.property.STR,
                "MNY": life.property.MNY,
            }
            state["events"] = list(life.run())
            state["stage"] = "done"
            await self._send_life_result(event, state)
        finally:
            state["running"] = False

    async def _on_confirm(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        if sum(state["alloc"].values()) != state["life"].property.total:
            await event.send(MessageChain([Plain("属性点还没分配完。")]))
            return
        await self._run_life(event)

    async def _send_long_text(self, event: AstrMessageEvent, text: str) -> None:
        """生图失败时只发一份完整 .md 文件，不再分条刷屏。"""
        fd, path = tempfile.mkstemp(suffix=".md", prefix="life_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                fp.write(text)
            await event.send(MessageChain([File(name="完整人生.md", file=path)]))
        except Exception:
            await event.send(MessageChain([Plain("长图生成失败，完整轨迹暂时无法发送，请稍后重试。")]))

    def _format_life(self, state: dict) -> str:
        life = state["life"]
        name = state.get("name", "你") or "你"
        text = f"{name}的命运正在重启....\n================================\n\n"
        text += f"{name}本次重生的基本信息如下：\n\n【你的天赋】\n--------------------------------\n"
        for i, t in enumerate(life.talent.talents, 1):
            text += f"{i}. 天赋：【{t.name}】\n   效果：{t.desc}\n\n"
        text += "【基础属性】\n--------------------------------\n"
        bp = state.get("base_props") or {
            "CHR": life.property.CHR,
            "INT": life.property.INT,
            "STR": life.property.STR,
            "MNY": life.property.MNY,
        }
        text += (
            f"颜值：{bp['CHR']}\n"
            f"智力：{bp['INT']}\n"
            f"体质：{bp['STR']}\n"
            f"家境：{bp['MNY']}\n\n"
        )
        text += "【人生经历】\n================================\n"
        text += "\n\n".join(
            "\n".join(str(x) for x in row) if isinstance(row, (list, tuple)) else str(row)
            for row in state.get("events") or []
        )
        text += "\n\n【人生总结】\n================================\n"
        text += life.property.gensummary()
        text += "\n================================"
        return text

    def _life_columns(self, state: dict) -> tuple[str, str]:
        life = state["life"]
        name = state.get("name", "你") or "你"
        rows = state.get("events") or []
        mid = max(1, len(rows) // 2)
        header = f"{name}的命运正在重启....\n================================\n\n"
        header += f"{name}本次重生的基本信息如下：\n\n【你的天赋】\n--------------------------------\n"
        for i, t in enumerate(life.talent.talents, 1):
            header += f"{i}. 天赋：【{t.name}】\n   效果：{t.desc}\n\n"
        header += "【基础属性】\n--------------------------------\n"
        bp = state.get("base_props") or {
            "CHR": life.property.CHR,
            "INT": life.property.INT,
            "STR": life.property.STR,
            "MNY": life.property.MNY,
        }
        header += (
            f"颜值：{bp['CHR']}\n"
            f"智力：{bp['INT']}\n"
            f"体质：{bp['STR']}\n"
            f"家境：{bp['MNY']}\n\n"
        )
        header += "【人生经历】\n================================\n"
        left = header + "\n\n".join(
            "\n".join(str(x) for x in row) if isinstance(row, (list, tuple)) else str(row)
            for row in rows[:mid]
        )
        right = "【人生经历（续）】\n================================\n"
        right += "\n\n".join(
            "\n".join(str(x) for x in row) if isinstance(row, (list, tuple)) else str(row)
            for row in rows[mid:]
        )
        right += "\n\n【人生总结】\n================================\n"
        right += life.property.gensummary()
        right += "\n================================"
        return left, right

    async def _render_life_columns(self, state: dict) -> str:
        from PIL import Image as PILImage

        left, right = self._life_columns(state)
        paths = []
        for text in (left, right):
            path = await self.text_to_image(text, return_url=False)
            paths.append(path)
        images = [PILImage.open(path).convert("RGB") for path in paths]
        width = sum(img.width for img in images)
        height = max(img.height for img in images)
        canvas = PILImage.new("RGB", (width, height), "white")
        x = 0
        for img in images:
            canvas.paste(img, (x, 0))
            x += img.width
        fd, out = tempfile.mkstemp(suffix=".jpg")
        os.close(fd)
        canvas.save(out, quality=85, optimize=True)
        self._temp_files.add(out)
        return self._compress_image(out)

    async def _send_stats(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state or state.get("stage") != "done":
            await event.send(MessageChain([Plain("你还没有完成一局，先走完一生才能看统计。")]))
            return
        life = state["life"]
        p = life.property
        name = state.get("name") or "你"
        text = (
            "## 本世统计\n\n"
            f"**玩家：{name}**\n\n"
            f"- 享年：**{p.AGE}**\n"
            f"- 颜值：**{p.CHR}**\n"
            f"- 智力：**{p.INT}**\n"
            f"- 体质：**{p.STR}**\n"
            f"- 家境：**{p.MNY}**\n"
            f"- 快乐：**{p.SPR}**\n"
            f"- 触发事件：**{len(p.EVT)}**\n"
            f"- 触发天赋：**{len(p.TLT)}**\n\n"
            + p.gensummary()
        )
        await self._send_card(event, text)

    async def _send_achievements(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state or state.get("stage") != "done":
            await event.send(MessageChain([Plain("你还没有完成一局，先走完一生才能看成就。")]))
            return
        life = state["life"]
        name = state.get("name") or "你"
        hits = []
        for a in self._achievements.values():
            cond = str(a.get("condition") or "").strip()
            if not cond:
                continue
            try:
                if parseCondition(cond)(life.property):
                    hits.append(a)
            except Exception:
                continue
        if not hits:
            text = f"## 本世成就\n\n**玩家：{name}**\n\n这一世没有触发成就。"
        else:
            text = f"## 本世成就\n\n**玩家：{name}**\n\n" + "\n".join(
                f"- **{a.get('name')}**：{a.get('description', '')}" for a in hits[:20]
            )
        await self._send_card(event, text)

    @filter.button_action()
    async def on_life_button(self, event: AstrMessageEvent) -> None:
        interaction = event.get_button_interaction()
        if interaction is None:
            return
        action_id = str(interaction.action_id or "")
        if not action_id.startswith("lr_"):
            return
        event.stop_event()
        data = interaction.data or {}
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                data = {}
        action = str(data.get("lr") or "")
        if action not in ("direct", "start", "stats", "achv"):
            state = self._sessions.get(self._session_key(event))
            if not state or str(state.get("owner_id") or "") != str(event.get_sender_id()):
                return
            if action in ("talent", "alloc", "begin", "retalent", "realloc", "confirm"):
                if str(data.get("g") or "") != str(state.get("gid") or ""):
                    return
        if action == "direct":
            await self._direct_image(event)
        elif action == "start":
            await self._start_interactive(event)
        elif action == "talent":
            await self._on_talent(event, int(data.get("idx") if data.get("idx") is not None else data.get("id") or 0), notify=False)
        elif action == "alloc":
            attr = str(data.get("a") or "")
            if attr:
                await self._on_alloc_attr(event, attr, int(data.get("v") or 0))
            else:
                await self._on_alloc_value(event, int(data.get("v") or 0))
        elif action == "confirm":
            await self._on_confirm(event)
        elif action == "stats":
            await self._send_stats(event)
        elif action == "achv":
            await self._send_achievements(event)
        elif action == "begin":
            await self._run_life(event)
        elif action == "retalent":
            state = self._sessions.get(self._session_key(event))
            if state:
                state["selected"] = []
                state["life"].talent.talents = []
                state["alloc"] = {"CHR": 0, "INT": 0, "STR": 0, "MNY": 0}
                state["alloc_index"] = 0
                state["stage"] = "talent"
                await self._send_talent_card(event)
        elif action == "realloc":
            state = self._sessions.get(self._session_key(event))
            if state:
                state["alloc"] = {"CHR": 0, "INT": 0, "STR": 0, "MNY": 0}
                state["alloc_index"] = 0
                state["stage"] = "alloc"
                await self._send_alloc_card(event)
        elif action == "restart":
            await self._start_interactive(event)

    @filter.event_message_type(EventMessageType.ALL)
    async def on_life_number(self, event: AstrMessageEvent) -> None:
        """互动阶段允许直接回复数字，不必点按钮。"""
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        stage = str(state.get("stage") or "")
        if stage not in ("talent", "alloc"):
            return
        text = event.get_message_str().strip()
        if not text:
            return
        # 必须是「纯数字」消息（允许空格/逗号/斜杠分隔）。
        # 原实现只要句子里有数字就吞掉并 stop_event，
        # 群友随口一句“今天出了 3 个金”就会被当成选天赋，还会挡住其他插件。
        if not re.fullmatch(r"[\d\s,，、+/]+", text):
            return
        if str(state.get("owner_id") or "") != str(event.get_sender_id()):
            return
        nums = [int(x) for x in re.findall(r"\d+", text)]
        if not nums:
            return
        event.stop_event()
        if stage == "talent":
            ok, msg = self._replace_talents(state, nums)
            if not ok:
                await event.send(MessageChain([Plain(msg)]))
                return
            await self._begin_alloc(event)
        else:
            if len(nums) != 4:
                await event.send(MessageChain([Plain("请一次回复四个数字，例如：`5 5 5 5`（颜值、智力、体质、家境）。")]))
                return
            ok, msg = self._apply_alloc_values(state, nums, reset=True)
            if not ok:
                await event.send(MessageChain([Plain(msg)]))
                return
            if int(state.get("alloc_index", 0)) >= 4:
                await self._send_confirm_card(event)

    @filter.command("重开", alias=['人生重来'])
    async def remake(self, event: AstrMessageEvent):
        """进入人生重来模式选择。"""
        key = self._session_key(event)
        self._origin_msg_ids[key] = str(getattr(event.message_obj, "message_id", "") or "")
        self._origin_names[key] = event.get_sender_name() or "你"
        self._prune_caches()
        await self._send_mode_card(event)
