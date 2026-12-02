"""Persistent, best-effort usage accounting for completed CLI turns."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
import json
import os
import tempfile

from pydantic_ai.messages import ModelResponse


class SessionUsage:
    def __init__(self, path: Path, session_id: str, has_history: bool):
        self.path = path
        if path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))
            if self.data.get("session_id") != session_id:
                raise ValueError("用量记录的 session ID 不匹配")
        else:
            self.data = {
                "session_id": session_id,
                "currency": "USD",
                "history_incomplete": has_history,
                "interrupted_turns": 0,
                "turns": [],
            }

    def record(self, result, model_name: str) -> None:
        usage = result.usage
        responses = [m for m in result.new_messages() if isinstance(m, ModelResponse)]
        known_cost = Decimal("0")
        unpriced = 0
        for response in responses:
            try:
                cost = response.usage.cost
                if cost is None:
                    cost = response.cost().total_price
                known_cost += Decimal(str(cost))
            except Exception:
                unpriced += 1
        # A run may include requests absent from its committed messages.
        unpriced += max(0, usage.requests - len(responses))
        self.data["turns"].append({
            "turn_id": str(uuid4()),
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "model": model_name,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "known_cost": str(known_cost),
            "unpriced_requests": unpriced,
        })
        self.save()

    def mark_incomplete(self) -> None:
        self.data["interrupted_turns"] += 1
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        turns = self.data["turns"]
        self.data["totals"] = {
            "input_tokens": sum(t["input_tokens"] for t in turns),
            "output_tokens": sum(t["output_tokens"] for t in turns),
            "cache_read_tokens": sum(t["cache_read_tokens"] for t in turns),
            "known_cost": str(sum((Decimal(t["known_cost"]) for t in turns), Decimal("0"))),
            "unpriced_requests": sum(t["unpriced_requests"] for t in turns),
        }
        fd, name = tempfile.mkstemp(prefix=".usage-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(self.data, file, ensure_ascii=False, indent=2)
                file.write("\n")
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def display(self) -> str:
        totals = self.data.get("totals", {})
        input_tokens = totals.get("input_tokens", 0)
        output_tokens = totals.get("output_tokens", 0)
        cost = totals.get("known_cost", "0")
        notes = []
        if totals.get("unpriced_requests", 0):
            notes.append(f"{totals['unpriced_requests']} 次请求费用未知")
        if self.data["history_incomplete"]:
            notes.append("旧会话历史未计入")
        if self.data["interrupted_turns"]:
            notes.append("中断或失败的对话未完整计入")
        suffix = f"（{'；'.join(notes)}）" if notes else ""
        return f"CLI 会话累计：输入 {input_tokens:,} tokens | 输出 {output_tokens:,} tokens | 已知估算费用 ${cost}{suffix}"
