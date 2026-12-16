"""공개 Actions 로그에는 상태 코드와 수치만 남기고 응답 본문은 노출하지 않는다."""
import re

from google.genai import errors, types


class GenerationStopped(RuntimeError):
    def __init__(self, task, finish, block):
        super().__init__(f"Gemini {task} 생성 중단 (finish_reason={finish}, block_reason={block})")
        self.finish = finish
        self.block = block


def _code(value):
    value = getattr(value, "value", value)
    return value if isinstance(value, str) and re.fullmatch(r"[A-Z0-9_]{1,64}", value) else "-"


def generate_checked(client, *, model, prompt, config, task):
    try:
        response = client.models.generate_content(model=model, contents=prompt, config=config)
    except errors.APIError as exc:
        # 서버 오류 메시지 전체에는 요청 내용이 포함될 수 있다.
        raise RuntimeError(
            f"Gemini {task} API 오류 HTTP={exc.code} status={_code(exc.status)}"
        ) from None

    candidates = response.candidates or []
    candidate = candidates[0] if candidates else None
    finish = _code(candidate.finish_reason) if candidate else "NO_CANDIDATE"
    block = _code(getattr(response.prompt_feedback, "block_reason", None))
    grounding = getattr(candidate, "grounding_metadata", None)
    queries = len(getattr(grounding, "web_search_queries", None) or [])
    chunks = len(getattr(grounding, "grounding_chunks", None) or [])
    usage = response.usage_metadata
    parts = getattr(getattr(candidate, "content", None), "parts", None) or []
    print("Google search calls reported:", sum(
        p.tool_call is not None and p.tool_call.tool_type == types.ToolType.GOOGLE_SEARCH_WEB
        for p in parts
    ))

    def count(field):
        value = getattr(usage, field, None)
        return value if value is not None else "-"

    print(
        f"Gemini {task} candidates={len(candidates)} finish_reason={finish} block_reason={block} "
        f"limit={config.max_output_tokens} input={count('prompt_token_count')} "
        f"output={count('candidates_token_count')} thoughts={count('thoughts_token_count')} "
        f"tool_input={count('tool_use_prompt_token_count')} total={count('total_token_count')} "
        f"reported_queries={queries} sources={chunks}",
        flush=True,
    )
    if not candidate or candidate.finish_reason != types.FinishReason.STOP or block != "-":
        raise GenerationStopped(task, finish, block)
    text = response.text
    if not text or not text.strip():
        raise RuntimeError(f"Gemini {task} 응답에 본문이 없습니다.")
    return text, chunks
