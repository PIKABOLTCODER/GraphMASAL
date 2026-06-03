import hashlib
import logging
import os
import re
from contextlib import redirect_stderr, redirect_stdout
from functools import lru_cache
from io import StringIO

import fitz
from sentence_transformers import SentenceTransformer

from src.graph.db import Neo4jConnection


def _verbose_pdf_ingestion() -> bool:
    return os.getenv("GRAPHMASAL_VERBOSE_INGESTION", "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _slugify(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return value or "pdf"


@lru_cache(maxsize=2)
def _get_embedding_model(model_name: str) -> SentenceTransformer:
    verbose = _verbose_pdf_ingestion()

    if verbose:
        return SentenceTransformer(model_name)

    logging.getLogger("transformers").setLevel(logging.ERROR)
    logging.getLogger("sentence_transformers").setLevel(logging.ERROR)

    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        return SentenceTransformer(model_name)


def _chunk_page_text(
    text: str,
    chunk_size: int = 900,
    overlap: int = 150
) -> list[str]:

    cleaned = re.sub(r"\s+", " ", text or "").strip()

    if not cleaned:
        return []

    chunks: list[str] = []

    start = 0

    while start < len(cleaned):

        end = min(len(cleaned), start + chunk_size)

        if end < len(cleaned):
            split_at = cleaned.rfind(" ", start, end)

            if split_at > start + (chunk_size // 2):
                end = split_at

        chunk = cleaned[start:end].strip()

        if chunk:
            chunks.append(chunk)

        if end >= len(cleaned):
            break

        start = max(end - overlap, start + 1)

    return chunks


class PdfEmbeddingPipeline:

    def __init__(
        self,
        conn: Neo4jConnection,
        model_name: str = "all-MiniLM-L6-v2",
        student_id: str = None
    ):

        self.conn = conn
        self.model_name = model_name
        self.student_id = student_id
        self.model = _get_embedding_model(model_name)

    def initialize_concept_schema(self) -> None:

        self.conn.query(
            "CREATE CONSTRAINT concept_id IF NOT EXISTS FOR (c:Concept) REQUIRE c.id IS UNIQUE;"
        )

        self.conn.query(
            """
            CREATE VECTOR INDEX concept_embedding IF NOT EXISTS
            FOR (c:Concept) ON (c.embedding)
            OPTIONS {indexConfig: {
             `vector.dimensions`: 384,
             `vector.similarity_function`: 'cosine'
            }}
            """
        )

    def _extract_and_store_concepts(
        self,
        document_id: str,
        file_name: str,
        all_chunks: list[str]
    ) -> int:

        if not all_chunks:
            return 0

        from collections import Counter

        text = " ".join(all_chunks).lower()

        text = re.sub(r"[^a-zA-Z0-9\s]", " ", text)

        stop_words = {
            "this", "that", "with", "from", "have", "were",
            "their", "there", "about", "would", "which",
            "when", "what", "where", "while", "shall",
            "could", "should", "into", "between",
            "through", "during", "before", "after",
            "because", "being", "under", "above",
            "these", "those", "they", "them",
            "then", "than", "also", "such",
            "only", "other", "some", "many",
            "more", "most", "each", "very",
            "much", "chapter", "example",
            "figure", "table", "equation",
            "page", "document", "text",
            "and", "the", "for", "are",
            "you", "your", "our", "not",
            "can", "has", "had", "was",
            "will", "may", "all", "any",
            "but", "out", "use", "using",
            "how", "why", "who", "its",
            "his", "her", "pdf"
        }

        words = [
            word for word in text.split()
            if len(word) > 4 and word not in stop_words
        ]

        if not words:
            return 0

        word_freq = Counter(words)

        top_concepts = word_freq.most_common(12)

        valid_concepts = []

        for word, freq in top_concepts:

            concept_id = _slugify(word)

            embedding = self.model.encode(word).tolist()

            valid_concepts.append({
                "id": concept_id,
                "name": word.title(),
                "desc": f"Important concept extracted from {file_name}",
                "embedding": embedding
            })

        if not valid_concepts:
            return 0

        self.conn.query(
            """
            UNWIND $concepts AS c
            MERGE (node:Concept {id: c.id})
            SET node.name = c.name,
                node.description = c.desc,
                node.source_document = $doc_id,
                node.embedding = c.embedding,
                node.updated_at = datetime(),
                node.created_at = coalesce(node.created_at, datetime())
            """,
            {
                "concepts": valid_concepts,
                "doc_id": document_id
            }
        )

        if self.student_id:

            self.conn.query(
                """
                MERGE (s:Student {id: $student_id})
                WITH s
                UNWIND $concepts AS c
                MATCH (node:Concept {id: c.id})
                MERGE (s)-[:HAS_EXTRACTED]->(node)
                """,
                {
                    "student_id": self.student_id,
                    "concepts": valid_concepts
                }
            )

        edges = [
            {
                "from_id": valid_concepts[i]["id"],
                "to_id": valid_concepts[i + 1]["id"]
            }
            for i in range(len(valid_concepts) - 1)
        ]

        if edges:

            self.conn.query(
                """
                UNWIND $edges AS edge
                MATCH (a:Concept {id: edge.from_id}),
                      (b:Concept {id: edge.to_id})
                MERGE (a)-[:IS_PREREQUISITE_FOR]->(b)
                """,
                {"edges": edges}
            )

        stored = len(valid_concepts)

        logging.info(
            f"Offline concept extraction complete: {stored} concepts"
        )

        return stored

    def ingest_pdf_bytes(
        self,
        file_name: str,
        file_bytes: bytes
    ) -> dict:

        doc = fitz.open(
            stream=file_bytes,
            filetype="pdf"
        )

        file_hash = hashlib.sha256(file_bytes).hexdigest()

        base_id = _slugify(PathSafe.stem(file_name))

        document_id = f"pdf-{base_id}-{file_hash[:12]}"

        self.conn.query(
            """
            MERGE (d:PDFDocument {id: $id})
            SET d.file_name = $file_name,
                d.sha256 = $sha256,
                d.page_count = $page_count,
                d.embedding_model = $embedding_model,
                d.updated_at = datetime(),
                d.created_at = coalesce(d.created_at, datetime())
            """,
            {
                "id": document_id,
                "file_name": file_name,
                "sha256": file_hash,
                "page_count": len(doc),
                "embedding_model": self.model_name,
            },
        )

        if self.student_id:

            self.conn.query(
                """
                MERGE (s:Student {id: $student_id})
                WITH s
                MATCH (d:PDFDocument {id: $document_id})
                MERGE (s)-[:HAS_UPLOADED]->(d)
                """,
                {
                    "student_id": self.student_id,
                    "document_id": document_id
                }
            )

        chunk_count = 0

        all_chunk_texts: list[str] = []

        for page_index in range(len(doc)):

            page = doc[page_index]

            page_text = page.get_text("text") or ""

            page_chunks = _chunk_page_text(page_text)

            if not page_chunks:
                continue

            all_chunk_texts.extend(page_chunks)

            embeddings = self.model.encode(page_chunks)

            for idx, (chunk_text, embedding) in enumerate(
                zip(page_chunks, embeddings),
                start=1
            ):

                chunk_id = f"{document_id}-p{page_index + 1}-c{idx}"

                self.conn.query(
                    """
                    MATCH (d:PDFDocument {id: $document_id})

                    MERGE (c:PDFChunk {id: $chunk_id})

                    SET c.document_id = $document_id,
                        c.file_name = $file_name,
                        c.page_number = $page_number,
                        c.chunk_number = $chunk_number,
                        c.content = $content,
                        c.embedding = $embedding,
                        c.updated_at = datetime(),
                        c.created_at = coalesce(c.created_at, datetime())

                    MERGE (d)-[:HAS_CHUNK]->(c)
                    """,
                    {
                        "document_id": document_id,
                        "chunk_id": chunk_id,
                        "file_name": file_name,
                        "page_number": page_index + 1,
                        "chunk_number": idx,
                        "content": chunk_text,
                        "embedding": embedding.tolist(),
                    },
                )

                chunk_count += 1

        page_count_total = len(doc)

        doc.close()

        self.initialize_concept_schema()

        concept_count = self._extract_and_store_concepts(
            document_id,
            file_name,
            all_chunk_texts
        )

        logging.info(
            f"Ingestion complete: {chunk_count} chunks, {concept_count} concepts"
        )

        return {
            "document_id": document_id,
            "file_name": file_name,
            "page_count": page_count_total,
            "chunk_count": chunk_count,
            "concept_count": concept_count,
            "sha256": file_hash,
        }

    def list_recent_documents(
        self,
        limit: int = 10
    ) -> list[dict]:

        match_clause = "MATCH (d:PDFDocument)"

        params = {"limit": limit}

        if self.student_id:

            match_clause = (
                "MATCH (s:Student {id: $student_id})"
                "-[:HAS_UPLOADED]->(d:PDFDocument)"
            )

            params["student_id"] = self.student_id

        records = self.conn.query(
            f"""
            {match_clause}

            OPTIONAL MATCH (d)-[:HAS_CHUNK]->(c:PDFChunk)

            RETURN d.id AS document_id,
                   d.file_name AS file_name,
                   d.page_count AS page_count,
                   count(c) AS chunk_count,
                   d.updated_at AS updated_at

            ORDER BY d.updated_at DESC

            LIMIT $limit
            """,
            params,
        )

        if not records:
            return []

        return [
            {
                "document_id": record["document_id"],
                "file_name": record["file_name"],
                "page_count": record["page_count"],
                "chunk_count": record["chunk_count"],
                "updated_at": str(record["updated_at"]),
            }
            for record in records
        ]


class PathSafe:

    @staticmethod
    def stem(file_name: str) -> str:

        normalized = (
            file_name.replace("\\", "/")
            .rsplit("/", 1)[-1]
        )

        if "." in normalized:
            return normalized.rsplit(".", 1)[0]

        return normalized