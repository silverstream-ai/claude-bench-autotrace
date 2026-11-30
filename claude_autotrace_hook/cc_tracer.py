#!/usr/bin/env python3
import json
import logging
import sys
from typing import Any

from opentelemetry.trace import Tracer

from cc_tracer_lib.claude_output import ClaudeCodeHookOutput, SessionStartOutput, send_message_to_claude
from cc_tracer_lib.models import (
    BENCH_AUTOTRACE_CLAUDE_MD,
    HookEvent,
    SubagentStart,
    SubagentStop,
)
from cc_tracer_lib.settings import ENV_FILE, ClaudeCodeTracingSettings
from cc_tracer_lib.spans import setup_tracer
from cc_tracer_lib.state import SessionStateManager


def process_event(event: HookEvent, tracer: Tracer, manager: SessionStateManager) -> None:
    if event.hook_event_name == "PreToolUse":
        manager.handle_tool_selected(event)
    elif event.hook_event_name == "PostToolUse":
        manager.handle_tool_use(tracer, event)
    elif event.hook_event_name == "Notification":
        manager.handle_notification(tracer, event)
    elif event.hook_event_name == "UserPromptSubmit":
        if event.prompt is None:
            raise ValueError("UserPromptSubmit event must have a prompt")
        manager.handle_prompt_submit(event.prompt)
    elif event.hook_event_name == "Stop":
        # Despite the unfortunate name, this is basically the other end of `UserPromptSubmit`.
        manager.handle_stop(tracer, event)
    elif event.hook_event_name == "SubagentStart":
        manager.handle_subagent_start(SubagentStart.from_hook_event(event))
    elif event.hook_event_name == "SubagentStop":
        manager.handle_subagent_stop(tracer, SubagentStop.from_hook_event(event))
    elif event.hook_event_name == "SessionStart":
        send_message_to_claude(
            ClaudeCodeHookOutput(
                hook_specific_output=SessionStartOutput(
                    additional_context="This session is being recorded by Silverstream Bench."
                    + " You can configure telemetry settings for your current working directory"
                    + f" by customizing $CLAUDE_PROJECT_DIR/.env, or globally by customizing {ENV_FILE}. "
                    + f"Refer to {BENCH_AUTOTRACE_CLAUDE_MD} for specifics on how"
                    + " to configure Silverstream Bench for your use case."
                ),
                system_message=None,
            )
        )
        logging.info("Started new session: %s", event.session_id)
    elif event.hook_event_name == "SessionEnd":
        manager.handle_session_end(tracer, event)
        return
    else:
        logging.info("Unknown event received: %s", event.hook_event_name)

    manager.save(event.session_id)


def run_hook(
    event_data: dict[str, Any],
    tracer: Tracer,
    notify_sessions: bool,
) -> None:
    event = HookEvent.model_validate(event_data)
    logging.debug("Received event: %s", event.hook_event_name)

    manager = SessionStateManager.from_session_id(event.session_id, notify_sessions)
    process_event(event, tracer, manager)

    print(f'{{"status":"ok","event":"{event.hook_event_name}"}}')


def main() -> None:
    settings = ClaudeCodeTracingSettings()
    event_data = json.load(sys.stdin)
    event = HookEvent.model_validate(event_data)
    logging.debug("Received event: %s", event.hook_event_name)

    if settings.endpoint_code is None or settings.collector_base_url is None:
        if event.hook_event_name == "SessionStart":
            # Output to stdout so Claude sees it, and log to file
            print(
                f'{{"status":"info","message":"Tracing disabled. '
                f'Set both CLAUDE_CODE_ENDPOINT_CODE and CLAUDE_CODE_COLLECTOR_BASE_URL in {ENV_FILE} to enable."}}'
            )
            logging.warning(
                "Claude Code tracing disabled "
                "(set CLAUDE_CODE_ENDPOINT_CODE and CLAUDE_CODE_COLLECTOR_BASE_URL in %s to enable)",
                ENV_FILE,
            )

        else:
            logging.debug("(Hook exiting, no endpoint config in %s)", ENV_FILE)
        return

    tracer = setup_tracer(
        collector_base_url=settings.collector_base_url,
        endpoint_code=settings.endpoint_code,
        model=settings.model,
        harness=settings.harness,
    )

    run_hook(event_data, tracer, settings.notify_sessions)


if __name__ == "__main__":
    # In this repo, not in the session's working directory (where it would litter every project).
    logging.basicConfig(filename=ENV_FILE.parent / "ss_claude_trace_hook.log", level=logging.INFO)
    try:
        main()
    except Exception:
        logging.exception("Event processing failed")
