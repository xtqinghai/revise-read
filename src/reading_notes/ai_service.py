from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable

from reading_notes.config import AppConfig
from reading_notes.models import AiAnswer, AiResult, AiReviewCard, Excerpt
from reading_notes.vector_utils import cosine_similarity, text_vector


class AiServiceError(RuntimeError):
    pass


class AiService:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def summarize(self, content: str) -> AiResult:
        if not self.config.ai_base_url or not self.config.ai_model:
            raise AiServiceError("请先在设置中配置 AI 服务地址和模型")
        endpoint = self.config.ai_base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        question_rule = (
            "生成 2 个思考问题" if self.config.ai_generate_questions else "questions 返回空数组"
        )
        prompt = (
            "请分析下面的读书摘录，返回严格 JSON，不要使用 Markdown。"
            "JSON 字段为 title（不超过18个汉字、具体清晰的摘录标题）、"
            "summary（一句话总结）、keywords（3到8个关键词数组）、"
            "tags（1到3个可复用的简短主题分类数组，例如心理、整理、习惯）、"
            f"questions（字符串数组，{question_rule}）。\n\n摘录：\n{content}"
        )
        result = self._request_json(prompt)
        return AiResult(
            title=str(result.get("title", "")).strip(),
            summary=str(result.get("summary", "")).strip(),
            keywords=[str(item).strip() for item in result.get("keywords", []) if str(item).strip()],
            tags=[str(item).strip() for item in result.get("tags", []) if str(item).strip()],
            questions=[str(item).strip() for item in result.get("questions", []) if str(item).strip()],
        )

    def ask(self, question: str, excerpts: list[Excerpt]) -> AiAnswer:
        if not excerpts:
            raise AiServiceError("没有可供 AI 分析的摘录")
        prompt, included = self._qa_prompt(question, excerpts)
        result = self._request_json(prompt)
        return self._answer_from_result(result, question, included, prompt)

    def ask_stream(
        self, question: str, excerpts: list[Excerpt], on_progress: Callable[[str], None]
    ) -> AiAnswer:
        prompt, included = self._qa_prompt(question, excerpts)
        result = self._request_stream_json(prompt, on_progress)
        return self._answer_from_result(result, question, included, prompt)

    def prepare_context(
        self, question: str, excerpts: list[Excerpt], *, summary: bool = False,
        limit: int = 120
    ) -> list[Excerpt]:
        if len(excerpts) <= limit:
            return excerpts
        if summary or not question.strip():
            step = len(excerpts) / limit
            return [excerpts[min(len(excerpts) - 1, int(index * step))] for index in range(limit)]
        query_vector = text_vector(question)
        scored = [
            (
                cosine_similarity(
                    query_vector,
                    text_vector(
                        "\n".join(
                            [item.title, item.content, item.summary, " ".join(item.tags)]
                        )
                    ),
                ),
                item,
            )
            for item in excerpts
        ]
        scored.sort(key=lambda value: value[0], reverse=True)
        return [item for _score, item in scored[:limit]]

    def _qa_prompt(
        self, question: str, excerpts: list[Excerpt]
    ) -> tuple[str, list[Excerpt]]:
        context_blocks: list[str] = []
        included: list[Excerpt] = []
        context_length = 0
        for item in excerpts:
            block = (
                f"[excerpt_id={item.id}]\n标题：{item.title}\n"
                f"内容：{item.content[:6000]}"
            )
            if context_blocks and context_length + len(block) > 120_000:
                break
            context_blocks.append(block)
            included.append(item)
            context_length += len(block)
        context = "\n\n".join(context_blocks)
        prompt = (
            "请仅依据给定读书摘录回答问题，不要补充摘录外的事实。"
            "返回严格 JSON，不要使用 Markdown。字段为 title（简短主题）、"
            "answer（有结构的中文回答，在相关句末用 [excerpt_id] 标明依据）、"
            "citations（实际引用的 excerpt_id 数组，只能使用上下文中存在的 ID）、"
            "keywords（3到8个关键词数组）。\n\n"
            f"问题：{question.strip()}\n\n摘录上下文：\n{context}"
        )
        return prompt, included

    def _answer_from_result(
        self,
        result: dict[str, object],
        question: str,
        included: list[Excerpt],
        prompt: str,
    ) -> AiAnswer:
        valid_ids = {item.id for item in included}
        citations = [
            str(item) for item in result.get("citations", []) if str(item) in valid_ids
        ]
        answer = str(result.get("answer", "")).strip()
        prompt_tokens = AiService._estimate_tokens(prompt)
        completion_tokens = AiService._estimate_tokens(answer)
        return AiAnswer(
            title=str(result.get("title", "")).strip() or question.strip()[:30],
            answer=answer,
            citations=list(dict.fromkeys(citations)),
            keywords=[str(item).strip() for item in result.get("keywords", []) if str(item).strip()],
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cost=self.estimate_cost(prompt_tokens, completion_tokens),
        )

    def summarize_books(self, excerpts: list[Excerpt]) -> AiAnswer:
        return self.ask(
            "请综合这些摘录，概括核心观点、观点之间的关系、可执行启示，并指出可能的矛盾或空白。",
            excerpts,
        )

    def reading_card(self, book_title: str, excerpts: list[Excerpt]) -> AiAnswer:
        if not excerpts:
            raise AiServiceError("没有可生成读书卡片的摘录")
        prompt, included = self._qa_prompt(
            (
                f"请为《{book_title}》生成一张结构化读书卡片。"
                "必须包含：核心观点、关键概念、章节或主题脉络、可执行启示、"
                "值得继续追问的问题、可能的矛盾或空白。"
                "回答使用 Markdown 小标题和列表。"
            ),
            excerpts,
        )
        result = self._request_json(prompt)
        return self._answer_from_result(result, f"{book_title}读书卡片", included, prompt)

    def review_cards(self, excerpts: list[Excerpt], count: int = 8) -> list[AiReviewCard]:
        if not excerpts:
            raise AiServiceError("没有可生成复习卡的摘录")
        selected = self.prepare_context("生成复习问答卡", excerpts, limit=80)
        context_blocks = [
            f"[excerpt_id={item.id}]\n标题：{item.title}\n内容：{item.content[:2400]}"
            for item in selected
        ]
        context = "\n\n".join(context_blocks)
        prompt = (
            "请基于下面读书摘录生成适合主动回忆的复习问答卡。"
            "返回严格 JSON，不要使用 Markdown。字段为 cards 数组。"
            "每张卡包含 question（具体问题）、answer（简洁答案）、"
            "excerpt_id（依据摘录 ID，只能从上下文中选择）、tags（1到3个标签数组）、"
            "difficulty（easy/normal/hard）。"
            f"最多生成 {max(1, min(30, count))} 张，避免重复问题。\n\n"
            f"摘录上下文：\n{context}"
        )
        result = self._request_json(prompt)
        valid_ids = {item.id for item in selected}
        cards: list[AiReviewCard] = []
        seen_questions: set[str] = set()
        raw_cards = result.get("cards", [])
        if not isinstance(raw_cards, list):
            raise AiServiceError("AI 返回格式不正确")
        for raw in raw_cards:
            if not isinstance(raw, dict):
                continue
            question = str(raw.get("question", "")).strip()
            answer = str(raw.get("answer", "")).strip()
            excerpt_id = str(raw.get("excerpt_id", "")).strip()
            if not question or not answer or question.casefold() in seen_questions:
                continue
            if excerpt_id not in valid_ids:
                excerpt_id = ""
            difficulty = str(raw.get("difficulty", "normal")).strip().casefold()
            if difficulty not in {"easy", "normal", "hard"}:
                difficulty = "normal"
            cards.append(
                AiReviewCard(
                    question=question,
                    answer=answer,
                    excerpt_id=excerpt_id,
                    tags=[
                        str(item).strip()
                        for item in raw.get("tags", [])
                        if str(item).strip()
                    ][:3],
                    difficulty=difficulty,
                )
            )
            seen_questions.add(question.casefold())
        return cards[:count]

    def _request_json(self, prompt: str) -> dict[str, object]:
        if not self.config.ai_base_url or not self.config.ai_model:
            raise AiServiceError("请先在设置中配置 AI 服务地址和模型")
        endpoint = self.config.ai_base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        payload = json.dumps(
            {
                "model": self.config.ai_model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.3,
                "response_format": {"type": "json_object"},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.config.ai_api_key:
            headers["Authorization"] = f"Bearer {self.config.ai_api_key}"
        request = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(
                request, timeout=self.config.ai_timeout_seconds
            ) as response:
                body = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise AiServiceError(f"AI 请求失败：{exc}") from exc
        try:
            message = body["choices"][0]["message"]["content"].strip()
            if message.startswith("```"):
                message = message.strip("`")
                if message.startswith("json"):
                    message = message[4:].lstrip()
            result = json.loads(message)
            if not isinstance(result, dict):
                raise TypeError("AI 返回值不是对象")
            return result
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise AiServiceError("AI 返回格式不正确") from exc

    def _request_stream_json(
        self, prompt: str, on_progress: Callable[[str], None]
    ) -> dict[str, object]:
        if not self.config.ai_base_url or not self.config.ai_model:
            raise AiServiceError("请先在设置中配置 AI 服务地址和模型")
        endpoint = self.config.ai_base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        payload = json.dumps(
            {
                "model": self.config.ai_model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.3,
                "response_format": {"type": "json_object"},
                "stream": True,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "text/event-stream",
        }
        if self.config.ai_api_key:
            headers["Authorization"] = f"Bearer {self.config.ai_api_key}"
        request = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
        chunks: list[str] = []
        try:
            with urllib.request.urlopen(
                request, timeout=self.config.ai_timeout_seconds
            ) as response:
                content_type = response.headers.get("Content-Type", "")
                if "text/event-stream" not in content_type:
                    body = json.loads(response.read().decode("utf-8"))
                    message = str(body["choices"][0]["message"]["content"])
                    on_progress(self._partial_answer(message))
                    return self._decode_json_content(message)
                for raw_line in response:
                    line = raw_line.decode("utf-8").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    event = json.loads(data)
                    delta = event.get("choices", [{}])[0].get("delta", {}).get("content", "")
                    if delta:
                        chunks.append(str(delta))
                        on_progress(self._partial_answer("".join(chunks)))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError) as exc:
            raise AiServiceError(f"AI 流式请求失败：{exc}") from exc
        return self._decode_json_content("".join(chunks))

    @staticmethod
    def _partial_answer(content: str) -> str:
        marker = '"answer"'
        start = content.find(marker)
        if start < 0:
            return "正在生成回答……"
        start = content.find('"', content.find(":", start) + 1)
        if start < 0:
            return "正在生成回答……"
        output: list[str] = []
        escaped = False
        for char in content[start + 1:]:
            if escaped:
                output.append({"n": "\n", "t": "\t"}.get(char, char))
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                break
            else:
                output.append(char)
        return "".join(output) or "正在生成回答……"

    @staticmethod
    def _decode_json_content(message: str) -> dict[str, object]:
        value = message.strip()
        if value.startswith("```"):
            value = value.strip("`")
            if value.startswith("json"):
                value = value[4:].lstrip()
        result = json.loads(value)
        if not isinstance(result, dict):
            raise AiServiceError("AI 返回格式不正确")
        return result

    def estimate_cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens * self.config.ai_input_price_per_1m
            + completion_tokens * self.config.ai_output_price_per_1m
        ) / 1_000_000

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return max(1, round(len(text) / 4)) if text else 0
