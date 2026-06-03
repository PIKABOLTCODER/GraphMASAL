import logging

from langchain_core.messages import (
    SystemMessage,
    HumanMessage,
    AIMessage,
)

from src.agents.llm import get_chat_model
from src.agents.state import AgentState


def diagnoser_node(state: AgentState):
    """
    The Diagnoser Agent.

    Detects whether the student is struggling with a concept.
    This version is fully compatible with Ollama models
    that DO NOT support LangChain tool calling.
    """

    print("\n--- [Diagnoser Agent] Executing ---")

    llm = get_chat_model(temperature=0)

    system_prompt = f"""
You are the Diagnostic Engine of an AI Tutor.

Student ID:
{state['student_id']}

Long-term memory:
{state.get('long_term_memory', 'No memory available.')}

Your job:
1. Analyze the student's message.
2. Detect whether the student is confused or struggling.
3. If they are struggling, identify the concept name.

IMPORTANT:
- Return ONLY valid JSON.
- Do not explain anything.
- Do not use markdown.
- Do not use tool calls.

Valid response formats:

If misconception detected:
{{
  "misconception_detected": true,
  "affected_concepts": ["paging"]
}}

If no misconception:
{{
  "misconception_detected": false,
  "affected_concepts": []
}}
"""

    messages = [SystemMessage(content=system_prompt)]

    for turn in state.get("chat_history", []):

        if turn.get("role") == "user":

            messages.append(
                HumanMessage(content=turn["content"])
            )

        elif turn.get("role") == "assistant":

            messages.append(
                AIMessage(content=turn["content"])
            )

    messages.append(
        HumanMessage(content=state["user_input"])
    )

    try:

        print("======== DIAGNOSER INPUT ========")
        print(messages)
        print("=================================")

        response = llm.invoke(messages)

        print("======== DIAGNOSER RESPONSE ========")
        print(response)
        print("====================================")

    except Exception as exc:

        logging.warning(
            "Diagnoser failed: %s",
            exc,
        )

        return {
            "misconception_detected": False,
            "affected_concepts": [],
        }

    raw_content = ""

    if response is not None:
        raw_content = response.content.strip()

    if not raw_content:

        print("Diagnoser returned empty response.")

        return {
            "misconception_detected": False,
            "affected_concepts": [],
        }

    # ------------------------------------------------------------
    # Parse JSON safely
    # ------------------------------------------------------------

    misconception_detected = False
    affected_concepts = []

    try:

        import json

        parsed = json.loads(raw_content)

        misconception_detected = bool(
            parsed.get("misconception_detected", False)
        )

        affected_concepts = parsed.get(
            "affected_concepts",
            [],
        )

        if not isinstance(affected_concepts, list):
            affected_concepts = []

    except Exception as parse_error:

        print(
            "Diagnoser JSON parse failed:",
            parse_error,
        )

        # Fallback heuristic detection
        lowered = state["user_input"].lower()

        misconception_keywords = [
            "don't understand",
            "dont understand",
            "confused",
            "failed",
            "struggling",
            "not getting",
            "hard",
            "difficult",
        ]

        if any(k in lowered for k in misconception_keywords):

            misconception_detected = True

            if "paging" in lowered:
                affected_concepts.append("paging")

            elif "memory" in lowered:
                affected_concepts.append(
                    "memory-virtualization"
                )

            elif "file" in lowered:
                affected_concepts.append(
                    "file-systems"
                )

            elif "lock" in lowered:
                affected_concepts.append(
                    "locks"
                )

    # ------------------------------------------------------------
    # Normalize concepts
    # ------------------------------------------------------------

    normalized = []

    for concept in affected_concepts:

        if not isinstance(concept, str):
            continue

        clean = (
            concept.strip()
            .lower()
            .replace(" ", "-")
        )

        if clean:
            normalized.append(clean)

    affected_concepts = list(set(normalized))

    # ------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------

    if misconception_detected:

        print(
            f"Diagnoser detected misconception: "
            f"{affected_concepts}"
        )

    else:

        print("Diagnoser: No misconceptions detected.")

    # ------------------------------------------------------------
    # Return updated state
    # ------------------------------------------------------------

    return {
        "misconception_detected": misconception_detected,
        "affected_concepts": affected_concepts,
    }