"""MD2. Giao diện dòng lệnh để người lái từng bước (không cần thư viện ngoài).

Trước mỗi lần gọi model: Enter = tiếp tục, `n <ghi chú>` = bổ sung chỉ dẫn, `q` = huỷ.
Trong lúc chờ nhập, lượt chạy tạm dừng.
"""
from __future__ import annotations

from agent.core import Cancelled


class SteeredProvider:
    def __init__(self, inner, notes: list, ask=input, show=print):
        self.inner, self.notes, self.ask, self.show = inner, notes, ask, show
        self.name = f"{inner.name} (nguoi lai)"

    def decide(self, context: dict) -> dict:
        while True:
            self.show(f"\n-- san sang goi model ({len(context['history'])} bang chung, con "
                      f"{context.get('remaining_tool_calls')} luot cong cu). "
                      "[Enter] tiep | n <ghi chu> | q huy")
            try:
                command = self.ask("> ").strip()
            except (EOFError, KeyboardInterrupt):
                raise Cancelled() from None
            if command == "q":
                raise Cancelled()
            if command.startswith("n "):
                self.notes.append(command[2:].strip()[:300])
                context["operator_notes"] = list(self.notes)
                self.show("   da them ghi chu")
                continue
            if not command:
                break
            self.show("   lenh khong hieu")
        decision = self.inner.decide(context)
        what = decision.get("name") if decision.get("type") == "tool" else "nop bao cao"
        self.show(f"   model chon: {what}")
        return decision
