import re
import json
import math
import os
import hashlib
from io import BytesIO
from dataclasses import dataclass
from pathlib import Path

from openai import OpenAI
from docx import Document
from pypdf import PdfReader


@dataclass
class KnowledgeChunk:
    content: str
    path: str
    score: float


class LocalKnowledgeService:
    """A dependency-free local knowledge base for Markdown and text files."""

    def __init__(self, directory_name: str = "knowledge") -> None:
        self.directory_name = directory_name
        self.embedding_model = os.getenv("OPENAI_EMBEDDING_MODEL", "").strip()
        self._client = OpenAI() if self.embedding_model else None

    def _index_path(self, workspace: Path) -> Path:
        return (workspace / self.directory_name / ".agent-index.json").resolve()

    def _fingerprint(self, workspace: Path) -> str:
        digest = hashlib.sha256()
        for item in self.list_documents(workspace):
            digest.update(f"{item['path']}:{item['size']}:{item['updated_at']}".encode())
        return digest.hexdigest()

    def rebuild_index(self, workspace: Path) -> dict:
        root = (workspace / self.directory_name).resolve()
        root.mkdir(parents=True, exist_ok=True)
        chunks = []
        for document in self.list_documents(workspace):
            path = root / document["path"]
            text = path.read_text(encoding="utf-8")
            for index, content in enumerate(self._chunks(text)):
                chunks.append({"path": f"knowledge/{document['path']}", "index": index, "content": content, "embedding": None})
        vector_status = "disabled"
        if self._client and chunks:
            try:
                response = self._client.embeddings.create(
                    model=self.embedding_model,
                    input=[item["content"] for item in chunks],
                    encoding_format="float",
                )
                for item, embedding in zip(chunks, response.data):
                    item["embedding"] = embedding.embedding
                vector_status = "ready"
            except Exception as exc:
                vector_status = f"fallback: {type(exc).__name__}"
        data = {"fingerprint": self._fingerprint(workspace), "model": self.embedding_model or None, "vector_status": vector_status, "chunks": chunks}
        self._index_path(workspace).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    def _load_index(self, workspace: Path) -> dict:
        path = self._index_path(workspace)
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("fingerprint") == self._fingerprint(workspace) and data.get("model") == (self.embedding_model or None):
                    return data
            except (OSError, ValueError):
                pass
        return self.rebuild_index(workspace)

    @staticmethod
    def _cosine(left: list[float], right: list[float]) -> float:
        dot = sum(a * b for a, b in zip(left, right))
        norm = math.sqrt(sum(a * a for a in left) * sum(b * b for b in right))
        return dot / norm if norm else 0.0

    @staticmethod
    def _terms(text: str) -> set[str]:
        lowered = text.lower()
        words = set(re.findall(r"[a-z0-9_\-]{2,}|[\u4e00-\u9fff]{2,}", lowered))
        chinese = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
        words.update(chinese[index:index + 2] for index in range(max(0, len(chinese) - 1)))
        return words

    @staticmethod
    def _chunks(text: str, size: int = 1800, overlap: int = 200):
        start = 0
        while start < len(text):
            yield text[start:start + size]
            start += size - overlap

    def search(self, workspace: Path, query: str, top_k: int = 5) -> list[KnowledgeChunk]:
        root = (workspace / self.directory_name).resolve()
        if not root.is_dir() or workspace != root and workspace not in root.parents:
            return []
        query_terms = self._terms(query)
        if not query_terms:
            return []
        data = self._load_index(workspace)
        query_embedding = None
        if self._client and data.get("vector_status") == "ready":
            try:
                query_embedding = self._client.embeddings.create(model=self.embedding_model, input=query, encoding_format="float").data[0].embedding
            except Exception:
                pass
        results: list[KnowledgeChunk] = []
        for item in data["chunks"]:
            matches = query_terms & self._terms(item["content"])
            lexical = len(matches) / max(1, len(query_terms))
            vector = self._cosine(query_embedding, item["embedding"]) if query_embedding and item.get("embedding") else 0.0
            score = lexical * 0.4 + vector * 0.6 if query_embedding else lexical
            if score > 0:
                results.append(KnowledgeChunk(item["content"], item["path"], score))
        return sorted(results, key=lambda item: item.score, reverse=True)[:top_k]

    def _document_path(self, workspace: Path, relative_path: str) -> Path:
        root = (workspace / self.directory_name).resolve()
        target = (root / relative_path).resolve()
        if target == root or root not in target.parents:
            raise ValueError("知识库路径不合法")
        if target.suffix.lower() not in {".md", ".txt"}:
            raise ValueError("知识库仅支持 .md 和 .txt 文件")
        return target

    def list_documents(self, workspace: Path) -> list[dict]:
        root = (workspace / self.directory_name).resolve()
        if not root.is_dir():
            return []
        documents = []
        for path in root.rglob("*"):
            if path.is_file() and path.suffix.lower() in {".md", ".txt"}:
                stat = path.stat()
                documents.append({"path": path.relative_to(root).as_posix(), "size": stat.st_size, "updated_at": stat.st_mtime})
        return sorted(documents, key=lambda item: item["path"])

    def write_document(self, workspace: Path, relative_path: str, content: str) -> None:
        target = self._document_path(workspace, relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.rebuild_index(workspace)

    def read_document(self, workspace: Path, relative_path: str) -> str:
        target = self._document_path(workspace, relative_path)
        if not target.is_file():
            raise FileNotFoundError(relative_path)
        return target.read_text(encoding="utf-8")

    def delete_document(self, workspace: Path, relative_path: str) -> None:
        target = self._document_path(workspace, relative_path)
        if not target.is_file():
            raise FileNotFoundError(relative_path)
        target.unlink()
        self.rebuild_index(workspace)

    def index_status(self, workspace: Path) -> dict:
        data = self._load_index(workspace)
        return {"model": data.get("model"), "vector_status": data.get("vector_status"), "chunks": len(data.get("chunks", []))}

    @staticmethod
    def _safe_stem(filename: str) -> str:
        stem = Path(filename).stem.strip()
        cleaned = re.sub(r"[^\w\-\u4e00-\u9fff]+", "-", stem, flags=re.UNICODE).strip("-_")
        return cleaned[:100] or "document"

    def import_document(self, workspace: Path, filename: str, raw: bytes) -> dict:
        suffix = Path(filename).suffix.lower()
        if suffix not in {".pdf", ".docx", ".md", ".txt"}:
            raise ValueError("仅支持 PDF、DOCX、Markdown 和 TXT")
        if not raw:
            raise ValueError("文件内容为空")
        if suffix == ".pdf":
            reader = PdfReader(BytesIO(raw))
            pages = [f"## 第 {index} 页\n\n{page.extract_text() or ''}" for index, page in enumerate(reader.pages, 1)]
            text = f"# {Path(filename).name}\n\n" + "\n\n".join(pages)
        elif suffix == ".docx":
            document = Document(BytesIO(raw))
            paragraphs = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
            text = f"# {Path(filename).name}\n\n" + "\n\n".join(paragraphs)
        else:
            text = raw.decode("utf-8")
        if not text.strip():
            raise ValueError("没有解析出可检索文本")
        content_id = hashlib.sha256(raw).hexdigest()[:8]
        relative = f"imported/{self._safe_stem(filename)}-{content_id}.md"
        target = self._document_path(workspace, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return {"filename": filename, "path": relative, "characters": len(text), "status": "imported"}

    def format_results(self, results: list[KnowledgeChunk]) -> str:
        if not results:
            return "知识库中没有找到相关内容。"
        return "\n\n".join(
            f"[来源：{item.path}，匹配度：{item.score:.2f}]\n{item.content}"
            for item in results
        )
