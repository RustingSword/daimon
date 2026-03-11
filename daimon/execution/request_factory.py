from __future__ import annotations

from daimon.execution.intent import ExecutionIntent, ExecutionProfile
from daimon.pipeline.execution import ExecutionRequest
from daimon.storage import Storage


class ExecutionRequestFactory:
    def __init__(self, storage: Storage) -> None:
        self._storage = storage

    async def build(self, intent: ExecutionIntent, profile: ExecutionProfile) -> ExecutionRequest:
        message_session = None
        active_session = None

        if (
            profile.allow_reply_session
            and intent.reply_to_message_id is not None
            and not intent.force_new_session
        ):
            message_session = await self._storage.get_message_session(
                intent.chat_id, intent.reply_to_message_id
            )
            if message_session and profile.activate_reply_session:
                await self._storage.activate_session(intent.chat_id, message_session.session_id)

        if profile.allow_active_session and not intent.force_new_session:
            active_session = await self._storage.get_session(intent.chat_id)

        response_session = message_session or active_session
        session_provider = response_session.provider if response_session else None
        session_thread_id = response_session.thread_id if response_session else None

        provider_candidates: list[str | None] = [intent.requested_provider]
        if not intent.force_new_session and session_provider:
            provider_candidates.append(session_provider)
        if profile.default_provider:
            provider_candidates.append(profile.default_provider)

        return ExecutionRequest(
            chat_id=intent.chat_id,
            text=intent.text,
            attachments=list(intent.attachments),
            provider_candidates=tuple(provider_candidates),
            requested_provider=intent.requested_provider,
            reject_invalid_provider=profile.reject_invalid_provider,
            invalid_provider_message=profile.invalid_provider_message,
            session_thread_id=None if intent.force_new_session else session_thread_id,
            response_session_id=None
            if intent.force_new_session or response_session is None
            else response_session.session_id,
            response_thread_id=None
            if intent.force_new_session or response_session is None
            else response_session.thread_id,
            activate_on_start=profile.activate_on_start,
            activate_on_complete=self._activate_on_complete(profile, response_session),
            with_session_prefix=profile.with_session_prefix,
            verbosity_override=intent.verbosity_override,
            include_agents_instructions=profile.include_agents_instructions,
            timeout_message=profile.timeout_message,
            failure_message_prefix=profile.failure_message_prefix,
            corrupted_session_message=profile.corrupted_session_message,
            start_message_factory=profile.start_message_factory,
            completion_message_factory=profile.completion_message_factory,
        )

    def _activate_on_complete(self, profile: ExecutionProfile, response_session) -> bool:
        policy = profile.activate_on_complete_policy.strip().lower()
        if policy == "always":
            return True
        if policy == "never":
            return False
        return response_session is None
