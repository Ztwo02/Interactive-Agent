"""Optional, bounded, offline Chinese embedding. No model hub imports or downloads."""
from __future__ import annotations

from array import array
from functools import lru_cache
from hashlib import sha256
import math
import os
from pathlib import Path
import sys
from threading import Lock
import time
from uuid import uuid4

from . import ledger
from .models import ModelAttempt, Run
from .store import Conflict, iso

MODEL = "bge-small-zh-v1.5/Xenova/75c43b0-int8"
DIM = 512
_MUTEX = Lock()
# Public BGE artifact checksums, compared against the two operator-supplied files.
_MODEL_SHA256 = "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"
_VOCAB_SHA256 = "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"
_DIGESTS = {
    "model.onnx": _MODEL_SHA256,
    "tokenizer.json": _VOCAB_SHA256,
}


def configured():
    return os.getenv("IA_VECTOR_DIR", "")


@lru_cache(maxsize=1)
def encoder(directory):
    for f, digest in _DIGESTS.items():
        if sha256((Path(directory)/f).read_bytes()).hexdigest() != digest:
            raise ValueError("检索模型与登记的版本不一致。")
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    # The native uploader can initialize during import, before the Python API exists.
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    import onnxruntime as ort
    from tokenizers import Tokenizer
    ort.disable_telemetry_events()
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = settings.inter_op_num_threads = 1
    settings.add_session_config_entry("session.intra_op.allow_spinning", "0")
    tokenizer = Tokenizer.from_file(str(Path(directory)/"tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    session = ort.InferenceSession(str(Path(directory)/"model.onnx"), sess_options=settings,
                                   providers=["CPUExecutionProvider"])
    return tokenizer, session


def pack(values):
    a = array("f", values)
    if len(a) != DIM or not all(map(math.isfinite, a)):
        raise ValueError("向量维度或数值无效。")
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def unpack(data):
    a = array("f")
    a.frombytes(data)
    if sys.byteorder != "little":
        a.byteswap()
    if len(a) != DIM:
        raise ValueError("向量维度不匹配。")
    return a


def similarity(a, b):
    return sum(l*r for l, r in zip(a, b, strict=True))


def embed(text, *, query=False, store=None, project=None, run_id=None, job_id=None, validate=None, recovery=False):
    """One sequence per inference. Reserve before execution and settle the actual tokenizer count."""
    folder = configured()
    if not folder:
        return None
    with _MUTEX:
        tokenizer, session = encoder(folder)
        import numpy as np
        tokens = tokenizer.encode(("为这个句子生成表示以用于检索相关文章：" if query else "") + text)
        inputs = {k: np.asarray([v], dtype=np.int64) for k, v in (
            ("input_ids", tokens.ids), ("attention_mask", tokens.attention_mask),
            ("token_type_ids", tokens.type_ids))}
        start = time.time()
        aid = str(uuid4())
        if store:
            if bool(run_id) == bool(job_id):
                raise ValueError("向量化须关联一个输入或索引任务。")
            with store.tx(recovery=recovery) as db:
                if validate:
                    validate(db)
                run = db.get(Run, run_id) if run_id else None
                if run_id and (not run or run.status not in {"running", "echoed"}):
                    raise Conflict("任务状态已变化。")
                ledger.reserve(db, ModelAttempt(id=aid, project=project, kind="embedding",
                    run_id=run_id, host=run.host if run else None, job_id=job_id, model=MODEL,
                    created=start, day=iso(start)[:10], reserve=len(tokens.ids)))
        succeeded = False
        try:
            hidden = session.run(["last_hidden_state"], inputs)[0][0, 0]
            result = pack(hidden / np.linalg.norm(hidden))
            succeeded = True
            return result
        finally:
            if store:
                with store.tx(recovery=recovery) as db:
                    row = db.get(ModelAttempt, aid, with_for_update=True)
                    ledger.settle(db, row, dict(outcome="complete" if succeeded else "unknown",
                        input_tokens=len(tokens.ids) if succeeded else None, output_tokens=0 if succeeded else None,
                        duration_ms=int((time.time()-start)*1000)))
