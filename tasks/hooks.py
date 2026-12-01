"""后台任务的步骤钩子：把每一步写进 trace 和队列日志。

后台任务走 tool_loop_agent，不经过消息流水线，没有现成的 agent_start /
agent_tool_call 记录；这里自己补上，顺带把每步落成一行日志。
"""

from __future__ import annotations

from astrbot.core.agent.hooks import BaseAgentRunHooks


class TaskRunHooks(BaseAgentRunHooks):
    """把后台任务的每一步写进 trace 和队列日志。

    后台任务走 tool_loop_agent，不经过消息流水线，所以没有现成的
    agent_start / agent_tool_call 记录；这里自己补上，顺带把每步落成
    一行日志，WebUI 点开能看到完整步骤。
    """

    def __init__(self, trace, on_step):
        self.trace = trace
        self.on_step = on_step

    async def on_agent_begin(self, run_context) -> None:
        try:
            self.trace.record(
                "agent_start",
                kind="agent",
                status="running",
                runner_type="local",
                source="eigenflux_task",
            )
        except Exception:  # noqa: BLE001
            pass
        self.on_step("model", "模型开始判断")

    async def on_tool_start(self, run_context, tool, tool_args) -> None:
        name = str(getattr(tool, "name", "") or "unknown")
        try:
            self.trace.record("agent_tool_call", tool_name=name)
        except Exception:  # noqa: BLE001
            pass
        self.on_step("tool", f"调用工具 {name}", tool_args)

    async def on_tool_end(self, run_context, tool, tool_args, tool_result) -> None:
        name = str(getattr(tool, "name", "") or "unknown")
        text = ""
        try:
            content = getattr(tool_result, "content", None)
            if isinstance(content, list) and content:
                text = str(getattr(content[0], "text", "") or "")
            elif content is not None:
                text = str(content)
        except Exception:  # noqa: BLE001
            text = ""
        # 配对 on_tool_start 里的 agent_tool_call，别让工具 span 挂着
        try:
            self.trace.record("agent_tool_result", tool_result=text)
        except Exception:  # noqa: BLE001
            pass
        self.on_step("result", f"{name} 返回", text)

    async def on_agent_done(self, run_context, llm_response) -> None:
        try:
            self.trace.record(
                "agent_end", kind="agent", status="success", runner_type="local"
            )
        except Exception:  # noqa: BLE001
            pass
