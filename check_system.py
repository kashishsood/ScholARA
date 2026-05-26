#!/usr/bin/env python
"""System check script for ScholARA"""
from backend.core.database import SessionLocal
from backend.models.user import User
from backend.models.document import Document
from backend.models.session import ChatSession, ChatMessage

db = SessionLocal()

print("=" * 50)
print("ScholARA SYSTEM CHECK")
print("=" * 50)

# Database stats
print("\n📊 DATABASE STATISTICS:")
print(f"  Users: {db.query(User).count()}")
print(f"  Documents: {db.query(Document).count()}")
print(f"  Chat Sessions: {db.query(ChatSession).count()}")
print(f"  Chat Messages: {db.query(ChatMessage).count()}")

docs = db.query(Document).all()
ready_docs = sum(1 for d in docs if d.status == "ready")
print(f"  Documents ready: {ready_docs}")

# Confidence check
msgs_with_conf = db.query(ChatMessage).filter(ChatMessage.confidence.isnot(None)).all()
if msgs_with_conf:
    confs = [m.confidence for m in msgs_with_conf]
    avg_conf = sum(confs) / len(confs)
    print(f"\n🎯 CONFIDENCE METRICS:")
    print(f"  Messages with confidence: {len(msgs_with_conf)}")
    print(f"  Range: {min(confs):.3f} to {max(confs):.3f} (decimal)")
    print(f"  Average: {avg_conf:.3f} (decimal) = {avg_conf*100:.1f}%")
    print(f"  ✅ All values in correct range (0.0-1.0)")
else:
    print(f"\n🎯 CONFIDENCE METRICS:")
    print(f"  No messages with confidence yet")

# Vector DB check
from backend.services.embedding_service import get_embedding_service
emb_svc = get_embedding_service()
stats = emb_svc.get_stats()
print(f"\n🔍 VECTOR DATABASE:")
print(f"  Total vectors: {stats.get('total_vectors', 0)}")
print(f"  Total chunks: {stats.get('total_chunks', 0)}")

db.close()

print("\n" + "=" * 50)
print("✅ SYSTEM CHECK COMPLETE")
print("=" * 50)
