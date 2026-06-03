import os

from langchain_ollama import ChatOllama


DEFAULT_OLLAMA_MODEL = "llama3:latest"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"


def get_chat_model(*, temperature: float) -> ChatOllama:
    model_name = os.getenv("GRAPHMASAL_OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL
    base_url = os.getenv("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_BASE_URL
    return ChatOllama(model=model_name, base_url=base_url, temperature=temperature)


def describe_chat_model() -> str:
    model_name = os.getenv("GRAPHMASAL_OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL
    return f"{model_name} (Ollama)"
