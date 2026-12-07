from astrbot.api.event import filter, AstrMessageEvent, MessageChain, MessageEventResult
from astrbot.api.star import Context, Star, register
from astrbot.api.message_components import ActionRow, Button, Image, Plain
from .core.Life import Life
from .core.Utils import parseCondition
import random
import os
import json
import asyncio
import tempfile

@register("liferestart", "AstrBot", "人生重开模拟器", "1.1.0")
class LifeRestartPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        
        self.data_dir = os.path.join(os.path.dirname(__file__), "data")
        os.makedirs(self.data_dir, exist_ok=True)
        
        try:
            Life.load(self.data_dir)
        except Exception as e:
            raise

        self._sessions: dict[str, dict] = {}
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
        return str(getattr(event, "unified_msg_origin", "") or f"{event.get_sender_id()}:{getattr(getattr(event, 'message_obj', None), 'group_id', '')}")

    @staticmethod
    def _button(label: str, button_id: str, data: dict, style=None):
        return Button(
            id=button_id,
            label=label,
            action=Button.CallbackAction(data=data),
            style=style or Button.Style.DEFAULT,
        )

    async def _send_card(self, event: AstrMessageEvent, text: str, rows=None) -> None:
        chain = MessageChain(chain=[Plain(text)] + list(rows or []))
        chain.use_markdown(True)
        try:
            await event.send(chain)
        except Exception:
            await event.send(MessageChain([Plain(text)]))

    async def _send_mode_card(self, event: AstrMessageEvent) -> None:
        text = (
            "## 人生重来\n\n"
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
        life.setTalentHandler(lambda ts: random.choice(ts).id)
        life.setPropertyhandler(self.genp)
        return life

    def _compress_image(self, path: str, limit: int = 4_500_000) -> str:
        """QQ 官机图片上传有大小限制；超限时压缩成长图 JPEG。"""
        try:
            if not path or not os.path.isfile(path) or os.path.getsize(path) <= limit:
                return path
            from PIL import Image as PILImage

            image = PILImage.open(path)
            for width in (700, 600, 500):
                if width > image.width:
                    width = image.width
                height = max(1, int(image.height * width / image.width))
                resized = image.resize((width, height), PILImage.LANCZOS)
                for quality in (70, 60, 50):
                    fd, out = tempfile.mkstemp(suffix=".jpg")
                    os.close(fd)
                    resized.save(out, quality=quality, optimize=True)
                    if os.path.getsize(out) <= limit:
                        return out
            return path
        except Exception:
            return path

    async def _direct_image(self, event: AstrMessageEvent) -> None:
        """保留原随机直接出图逻辑。"""
        try:
            life = self._new_life()
            if not life.choose():
                await event.send(MessageChain([Plain("初始化人生失败，请稍后再试")]))
                return
            name = event.get_sender_name()
            all_text = "你的命运正在重启....\n================================\n\n"
            all_text += f"{name}本次重生的基本信息如下：\n\n【你的天赋】\n--------------------------------\n"
            for i, t in enumerate(life.talent.talents, 1):
                all_text += f"{i}. 天赋：【{t.name}】\n   效果：{t.desc}\n\n"
            all_text += "【基础属性】\n--------------------------------\n"
            all_text += (
                f"颜值：{life.property.CHR}\n"
                f"智力：{life.property.INT}\n"
                f"体质：{life.property.STR}\n"
                f"家境：{life.property.MNY}\n\n"
            )
            all_text += "【人生经历】\n================================\n"
            res = life.run()
            all_text += "\n\n".join("\n".join(x) for x in res)
            all_text += "\n\n【人生总结】\n================================\n"
            all_text += life.property.gensummary()
            all_text += "\n================================"
            url = await self.text_to_image(all_text)
            url = self._compress_image(url)
            await event.send(MessageChain([Image(file=url)]))
        except Exception as e:
            await event.send(MessageChain([Plain(f"发生错误：{e}")]))

    async def _start_interactive(self, event: AstrMessageEvent) -> None:
        life = self._new_life()
        candidates = list(life.talent.genTalents(10))
        key = self._session_key(event)
        self._sessions[key] = {
            "life": life,
            "candidates": candidates,
            "selected": [],
            "alloc": {"CHR": 0, "INT": 0, "STR": 0, "MNY": 0},
            "stage": "talent",
            "name": event.get_sender_name(),
        }
        await self._send_talent_card(event)

    async def _send_talent_card(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            await event.send(MessageChain([Plain("这一局已经结束，请重新发送「人生重来」。")]))
            return
        selected = state["selected"]
        lines = ["## 选择天赋", "", "请选择 **3** 个天赋。点选/取消，选满后进入属性分配。", ""]
        for i, t in enumerate(state["candidates"], 1):
            mark = "✅" if t.id in selected else "▫️"
            lines.append(f"{mark} **{i}. {t.name}**  \n　{t.desc}")
        lines.append("")
        lines.append(f"已选 **{len(selected)}/3**")
        if selected:
            lines.append("已选：" + "、".join(t.name for t in state["selected"]))
        rows = []
        buttons = []
        for i, t in enumerate(state["candidates"], 1):
            buttons.append(self._button(f"{i}.{t.name}", f"lr_t_{t.id}", {"lr": "talent", "id": t.id}, Button.Style.PRIMARY if t.id in selected else Button.Style.DEFAULT))
            if len(buttons) == 5:
                rows.append(ActionRow(buttons=buttons))
                buttons = []
        if buttons:
            rows.append(ActionRow(buttons=buttons))
        await self._send_card(event, "\n".join(lines), rows)

    async def _on_talent(self, event: AstrMessageEvent, tid: int) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            await event.send(MessageChain([Plain("这一局已经结束，请重新发送「人生重来」。")]))
            return
        life = state["life"]
        candidate = next((t for t in state["candidates"] if t.id == tid), None)
        if candidate is None:
            return
        selected = state["selected"]
        if candidate in selected:
            selected.remove(candidate)
            life.talent.talents = [t for t in life.talent.talents if t.id != tid]
            await self._send_talent_card(event)
            return
        if len(selected) >= 3:
            await event.send(MessageChain([Plain("已经选满 3 个天赋了；再点一次已选天赋可以取消。")]))
            return
        if any(candidate.isExclusiveWith(t) for t in selected):
            await event.send(MessageChain([Plain(f"「{candidate.name}」和已选天赋互斥，换一个吧。")]))
            return
        selected.append(candidate)
        life.talent.addTalent(candidate)
        if len(selected) == 3:
            await self._begin_alloc(event)
        else:
            await self._send_talent_card(event)

    async def _begin_alloc(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        state["life"].talent.updateTalentProp()
        state["alloc"] = {"CHR": 0, "INT": 0, "STR": 0, "MNY": 0}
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
        lines = [
            "## 分配属性",
            "",
            f"**可分配：{total} 点**（基础 20 + 天赋加成）",
            f"**剩余：{left} 点**",
            "",
            f"- 颜值：{alloc['CHR']}",
            f"- 智力：{alloc['INT']}",
            f"- 体质：{alloc['STR']}",
            f"- 家境：{alloc['MNY']}",
            "",
            "每项 0~10；分配完点「落笔」。",
        ]
        labels = [("CHR", "颜值"), ("INT", "智力"), ("STR", "体质"), ("MNY", "家境")]
        buttons = []
        for key, label in labels:
            buttons.append(self._button(f"{label} -", f"lr_a_{key}_m", {"lr": "alloc", "k": key, "d": -1}))
            buttons.append(self._button(f"{label} +", f"lr_a_{key}_p", {"lr": "alloc", "k": key, "d": 1}))
        buttons.append(self._button("落笔", "lr_confirm", {"lr": "confirm"}, Button.Style.SUCCESS))
        rows = []
        while buttons:
            rows.append(ActionRow(buttons=buttons[:5]))
            buttons = buttons[5:]
        await self._send_card(event, "\n".join(lines), rows)

    async def _on_alloc(self, event: AstrMessageEvent, key: str, delta: int) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        if key not in state["alloc"]:
            return
        alloc = state["alloc"]
        total = state["life"].property.total
        left = total - sum(alloc.values())
        new_value = alloc[key] + delta
        if new_value < 0 or new_value > 10:
            await event.send(MessageChain([Plain("每项属性只能在 0~10 之间。")]))
            return
        if delta > 0 and left <= 0:
            await event.send(MessageChain([Plain("点数已经用完了。")]))
            return
        alloc[key] = new_value
        await self._send_alloc_card(event)

    async def _on_confirm(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state:
            return
        alloc = state["alloc"]
        total = state["life"].property.total
        if sum(alloc.values()) != total:
            await event.send(MessageChain([Plain(f"还差 {total - sum(alloc.values())} 点没分配完。")]))
            return
        life = state["life"]
        life.property.apply(alloc)
        rows = list(life.run())
        state["events"] = rows
        state["stage"] = "done"
        summary = life.property.gensummary()
        body = self._format_life(state)
        rows_buttons = [
            ActionRow(buttons=[
                self._button("查看统计", "lr_stats", {"lr": "stats"}),
                self._button("查看成就", "lr_achv", {"lr": "achv"}),
            ]),
            ActionRow(buttons=[
                self._button("再次重开", "lr_restart", {"lr": "restart"}, Button.Style.PRIMARY),
                self._button("随缘一程", "lr_direct", {"lr": "direct"}, Button.Style.DEFAULT),
            ]),
        ]
        await self._send_card(event, body, rows_buttons)

    def _format_life(self, state: dict, limit: int = 2600) -> str:
        life = state["life"]
        name = state.get("name", "你")
        lines = [f"## {name} 的人生", ""]
        lines.append("**天赋**")
        lines.append("、".join(t.name for t in life.talent.talents))
        lines.append("")
        lines.append("**人生轨迹**")
        rows = state.get("events") or []
        picked = rows[-16:] if len(rows) > 16 else rows
        for row in picked:
            if isinstance(row, (list, tuple)):
                lines.append("\n".join(str(x) for x in row))
            else:
                lines.append(str(row))
        lines.append("")
        lines.append("**人生总结**")
        lines.append(life.property.gensummary())
        text = "\n".join(lines)
        if len(text) > limit:
            text = text[:limit] + "\n\n……（已截断）"
        return text

    async def _send_stats(self, event: AstrMessageEvent) -> None:
        state = self._sessions.get(self._session_key(event))
        if not state or state.get("stage") != "done":
            await event.send(MessageChain([Plain("先走完一生，才能看统计。")]))
            return
        life = state["life"]
        p = life.property
        text = (
            "## 本世统计\n\n"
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
            await event.send(MessageChain([Plain("先走完一生，才能看成就。")]))
            return
        life = state["life"]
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
            text = "## 本世成就\n\n这一世没有触发成就。"
        else:
            text = "## 本世成就\n\n" + "\n".join(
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
        if action == "direct":
            await self._direct_image(event)
        elif action == "start":
            await self._start_interactive(event)
        elif action == "talent":
            await self._on_talent(event, int(data.get("id") or 0))
        elif action == "alloc":
            await self._on_alloc(event, str(data.get("k") or ""), int(data.get("d") or 0))
        elif action == "confirm":
            await self._on_confirm(event)
        elif action == "stats":
            await self._send_stats(event)
        elif action == "achv":
            await self._send_achievements(event)
        elif action == "restart":
            await self._start_interactive(event)

    @filter.command("重开", alias=['人生重来'])
    async def remake(self, event: AstrMessageEvent):
        """进入人生重来模式选择。"""
        await self._send_mode_card(event)
