import urllib.parse

from langchain_core.messages import SystemMessage, HumanMessage, AIMessage

from src.agents.llm import get_chat_model
from src.agents.state import AgentState
from src.agents.tools import (
    hybrid_retrieval_tool,
    pdf_context_tool,
    store_memory_tool,
)


def _make_youtube_links(concept_name: str) -> str:
    encoded = urllib.parse.quote_plus(concept_name)

    links = [
        f"[🎥 {concept_name} — Tutorial](https://www.youtube.com/results?search_query={encoded}+tutorial+explained)",
        f"[🎬 {concept_name} — Visual Explanation](https://www.youtube.com/results?search_query={encoded}+visual+explanation+animation)",
    ]

    block = (
        "\n\n---\n"
        "**📺 Suggested Videos** *(click to search on YouTube)*\n"
        + "\n".join(f"- {l}" for l in links)
    )

    return block


def _build_messages_with_history(
    system_prompt: str,
    chat_history: list,
    current_input: str,
) -> list:

    messages = [SystemMessage(content=system_prompt)]

    for turn in chat_history:
        role = turn.get("role", "")
        content = turn.get("content", "")

        if role == "user":
            messages.append(HumanMessage(content=content))

        elif role == "assistant":
            messages.append(AIMessage(content=content))

    messages.append(HumanMessage(content=current_input))

    return messages


def _looks_like_pdf_question(text: str) -> bool:
    lowered = text.lower()

    return any(
        keyword in lowered
        for keyword in (
            "pdf",
            "document",
            "uploaded",
            "upload",
            "summary",
            "summarize",
            "summarise",
            "notes",
        )
    )


def _fallback_response(user_input: str, retrieval_context: str) -> str:

    if (
        not retrieval_context
        or "No uploaded PDF chunks found" in retrieval_context
    ):
        return (
            "I could not find any uploaded PDF text. "
            "Please upload a PDF first."
        )

    if _looks_like_pdf_question(user_input):

        excerpts = []

        for block in retrieval_context.split("\n\n"):

            stripped = block.strip()

            if stripped and not stripped.startswith("Uploaded PDF context"):
                excerpts.append(stripped)

            if len(excerpts) == 3:
                break

        if excerpts:

            joined = "\n\n".join(f"- {item}" for item in excerpts)

            return (
                "I found uploaded PDF content but the model "
                "did not generate a proper answer.\n\n"
                f"{joined}"
            )

    return (
        "The model returned an empty response. "
        "Please try again."
    )


def tutor_node(state: AgentState):

    print("\n--- [Tutor Agent] Executing ---")

    llm = get_chat_model(temperature=0.7)

    memory_context = state.get("long_term_memory", "")
    retrieval_context = state.get("retrieved_context", "")

    student_id = state["student_id"]
    user_input = state["user_input"]

    chat_history = state.get("chat_history", [])

    START_SIGNALS = {
        "lets start",
        "let's start",
        "yes",
        "ok",
        "okay",
        "sure",
        "go ahead",
        "start",
        "begin",
        "continue",
        "next",
        "proceed",
        "ready",
        "i'm ready",
        "yep",
        "yeah",
        "alright",
        "got it",
    }

    is_continuation = (
        user_input.strip().lower() in START_SIGNALS
    )

    # ------------------------------------------------------------
    # Retrieval Query
    # ------------------------------------------------------------

    active_plan = state.get("active_plan", [])
    next_concept_name = None

    if state.get("misconception_detected", False):

        affected = state.get("affected_concepts", [])

        query = ", ".join(affected) or user_input

    elif active_plan and (is_continuation or not chat_history):

        next_concept_id = active_plan[0]

        try:
            import os as _os
            from src.graph.db import Neo4jConnection as _Neo4jConn

            _conn = _Neo4jConn(
                _os.getenv("NEO4J_URI", ""),
                _os.getenv("NEO4J_USERNAME", ""),
                _os.getenv("NEO4J_PASSWORD", ""),
            )

            rows = _conn.query(
                """
                MATCH (c:Concept {id: $id})
                RETURN c.name AS name,
                       c.description AS desc
                LIMIT 1
                """,
                {"id": next_concept_id},
            )

            _conn.close()

            if rows:
                next_concept_name = rows[0]["name"]
                next_concept_desc = rows[0].get("desc", "")

                query = f"{next_concept_name}. {next_concept_desc}"

            else:
                query = next_concept_id

        except Exception as e:
            print("Concept lookup failed:", e)
            query = next_concept_id

    elif is_continuation and chat_history:

        last_ai = next(
            (
                t["content"]
                for t in reversed(chat_history)
                if t.get("role") == "assistant"
            ),
            user_input,
        )

        query = last_ai[:200]

    else:
        query = user_input

    # ------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------

    try:

        if _looks_like_pdf_question(user_input):

            print(
                f"Tutor invoking PDF retrieval with query: '{query[:80]}...'"
            )

            pdf_context = pdf_context_tool.invoke(
                {
                    "query": query,
                    "student_id": student_id,
                    "limit": 2,
                }
            )

            graph_context = hybrid_retrieval_tool.invoke(
                {
                    "query": query,
                    "student_id": student_id,
                }
            )

            retrieval_context = (
                f"{pdf_context}\n\n"
                f"Knowledge Graph context:\n{graph_context}"
            )

        else:

            retrieval_context = hybrid_retrieval_tool.invoke(
                {
                    "query": query,
                    "student_id": student_id,
                }
            )

    except Exception as retrieval_error:

        print("Retrieval error:", retrieval_error)

        retrieval_context = ""

    # ------------------------------------------------------------
    # System Prompt
    # ------------------------------------------------------------

    learning_paths = state.get("learning_paths", [])

    plan_section = ""

    if learning_paths:

        plan_section = f"""
ACTIVE LEARNING PLAN:
{chr(10).join(f"- {c}" for c in learning_paths)}

Current concept:
{learning_paths[0]}
"""

    system_prompt = f"""
You are an expert AI tutor.

Student:
{student_id}

Long-term memory:
{memory_context}

Retrieved knowledge:
{retrieval_context}

{plan_section}

RULES:
1. Teach clearly and directly.
2. Use simple explanations.
3. Always provide examples.
4. End with one quick check question.
5. Do not ask passive chatbot-style questions.
6. Keep responses concise but educational.
"""

    # ------------------------------------------------------------
    # Invoke Model
    # ------------------------------------------------------------

    messages = _build_messages_with_history(
        system_prompt,
        chat_history,
        user_input,
    )

    print("======== SENDING TO MODEL ========")
    print(messages)
    print("==================================")

    try:

        response = llm.invoke(messages)

        print("======== MODEL RESPONSE ========")
        print(response)
        print("================================")

    except Exception as exc:

        print("FULL ERROR:", repr(exc))

        response = None

    # ------------------------------------------------------------
    # Process Response
    # ------------------------------------------------------------

    if response is not None:
        final_content = response.content

    else:
        final_content = ""

    if not final_content:
        final_content = _fallback_response(
            user_input,
            retrieval_context,
        )

    # ------------------------------------------------------------
    # YouTube Suggestions
    # ------------------------------------------------------------

    is_new_concept_turn = (
        final_content and "### " in final_content
    )

    if is_new_concept_turn:

        concept_for_video = (
            state.get("learning_paths", [None])[0]
            or next_concept_name
        )

        if not concept_for_video:

            for line in final_content.splitlines():

                stripped = line.strip()

                if stripped.startswith("### "):
                    concept_for_video = stripped[4:].strip()
                    break

        if concept_for_video:

            print(
                f"Tutor: appending YouTube suggestions for '{concept_for_video}'"
            )

            final_content += _make_youtube_links(
                concept_for_video
            )

    # ------------------------------------------------------------
    # Update Chat History
    # ------------------------------------------------------------

    updated_chat_history = list(chat_history)

    updated_chat_history.append(
        {
            "role": "user",
            "content": user_input,
        }
    )

    updated_chat_history.append(
        {
            "role": "assistant",
            "content": final_content,
        }
    )

    # ------------------------------------------------------------
    # Store Memory
    # ------------------------------------------------------------

    try:

        memory_topics = (
            state.get("affected_concepts", [])
            or [state.get("route", "retrieve")]
        )

        store_memory_tool.invoke(
            {
                "student_id": student_id,
                "memory_type": state.get(
                    "route",
                    "retrieve",
                ),
                "content": (
                    f"User said: {user_input} | "
                    f"Tutor taught: {final_content[:300]}"
                ),
                "topics": ", ".join(memory_topics),
                "importance": 0.5,
            }
        )

    except Exception as memory_error:

        print("Memory store failed:", memory_error)

    # ------------------------------------------------------------
    # Return State
    # ------------------------------------------------------------

    return {
        "final_response": final_content,
        "retrieved_context": retrieval_context,
        "chat_history": updated_chat_history,
    }