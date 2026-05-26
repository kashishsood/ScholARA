"""
ScholARA — Agent Service
Implements a multi-agent workflow using LangGraph.
Nodes: Retriever, Reranker, Research (Synthesis), Fact Checker, Confidence.
"""

import math
from typing import TypedDict, List, Dict, Optional, Any
from langgraph.graph import StateGraph, END
from loguru import logger

from backend.services.embedding_service import get_embedding_service
from backend.services.rerank_service import get_rerank_service
from backend.services.llm_service import get_llm_service


class AgentState(TypedDict):
    query: str
    document_ids: Optional[List[int]]
    chat_history: List[Dict]
    retrieved_chunks: List[Dict]
    reranked_chunks: List[Dict]
    synthesis: str
    fact_check_result: str
    confidence: float
    final_answer: str


def retrieve_node(state: AgentState):
    """Retrieve top 20 chunks."""
    logger.info("Agent: Running Retriever")
    embedding_svc = get_embedding_service()
    chunks = embedding_svc.search(
        query=state["query"],
        top_k=20,
        document_ids=state["document_ids"],
    )
    return {"retrieved_chunks": chunks}


def rerank_node(state: AgentState):
    """Rerank chunks and keep top 5."""
    logger.info("Agent: Running Reranker")
    rerank_svc = get_rerank_service()
    chunks = state["retrieved_chunks"]
    top_5 = rerank_svc.rerank(state["query"], chunks, top_k=5)
    return {"reranked_chunks": top_5}


async def research_node(state: AgentState):
    """Synthesize answer using structured format."""
    logger.info("Agent: Running Research Synthesizer")
    llm_svc = get_llm_service()
    
    system_prompt = """You are ScholARA, an expert AI research assistant.
You must analyze the retrieved context and provide a highly structured response.
Format your answer EXACTLY using these headings:

Summary:
[Brief overview of the answer]

Key Findings:
- [Finding 1]
- [Finding 2]

Evidence:
[Cite specific details from the context]

Methodology:
[How the research was conducted, if applicable]

Limitations:
[Any limitations mentioned in the text]

Source Citations:
[List sources used]

Do not include a Confidence section. 
Be precise and cite sources using the format provided in the context blocks.
If the context is empty or irrelevant, state that you cannot find the information.
"""
    
    messages = [{"role": "system", "content": system_prompt}]
    for msg in state.get("chat_history", []):
        messages.append({"role": msg["role"], "content": msg["content"]})
        
    chunks = state.get("reranked_chunks", [])
    if chunks:
        context_text = "\n\n---\n\n".join([
            f"[Source: {c['filename']}, chunk {c['chunk_index'] + 1}, Section: {c.get('section', 'Unknown')}]\n{c['content']}"
            for c in chunks
        ])
        prompt = f"## Context\n{context_text}\n\n## Question\n{state['query']}"
    else:
        prompt = f"## Question\n{state['query']}\n\n(No context available)"
        
    messages.append({"role": "user", "content": prompt})
    
    response = await llm_svc.generate_response(messages)
    return {"synthesis": response}


async def fact_check_node(state: AgentState):
    """Verify claims in synthesis against chunks."""
    logger.info("Agent: Running Fact Checker")
    llm_svc = get_llm_service()
    
    # We use a lightweight check to ensure no gross hallucinations
    verify_prompt = f"""You are a Fact Checker. Review the context and the synthesis.
If the synthesis makes claims entirely unsupported by the context, write a brief correction.
Otherwise, just output 'VERIFIED'.

Context:
{state.get('reranked_chunks', [])}

Synthesis:
{state['synthesis']}
"""
    messages = [{"role": "user", "content": verify_prompt}]
    fact_check = await llm_svc.generate_response(messages)
    return {"fact_check_result": fact_check}


def confidence_node(state: AgentState):
    """Calculate confidence score based on retrieval, reranking, and citation."""
    logger.info("Agent: Running Confidence Calculator")
    chunks = state.get("reranked_chunks", [])
    
    if not chunks:
        confidence_decimal = 0.0
        confidence_pct = 0.0
    else:
        # 1. Retrieval Similarity Score (improved normalization)
        # Cosine similarity ranges from -1 to 1, but good matches are typically 0.3+
        # We normalize assuming 0.3 = baseline, 0.7+ = excellent
        sims = [c.get("similarity_score", 0) for c in chunks]
        avg_sim = sum(sims) / len(sims)
        # Map 0.3->0.5, 0.5->0.75, 0.7+->1.0
        if avg_sim >= 0.7:
            retrieval_sim = 1.0
        elif avg_sim >= 0.5:
            retrieval_sim = 0.75 + (avg_sim - 0.5) * 1.25  # Scale 0.5-0.7 to 0.75-1.0
        elif avg_sim >= 0.3:
            retrieval_sim = 0.5 + (avg_sim - 0.3) * 1.25   # Scale 0.3-0.5 to 0.5-0.75
        else:
            retrieval_sim = max(0.0, avg_sim / 0.3 * 0.5)  # Scale 0-0.3 to 0-0.5
        
        # 2. Reranker Score (improved sigmoid with better scaling)
        # CrossEncoder scores typically range from -10 to +10
        # Positive scores indicate good relevance
        def improved_sigmoid(x):
            # Shift and scale to make positive scores map to higher confidence
            # Score > 0 should give > 0.5, Score > 5 should give > 0.9
            return 1 / (1 + math.exp(-(x + 2) / 2))  # Shifted and scaled sigmoid
            
        r_scores = [improved_sigmoid(c.get("reranker_score", 0)) for c in chunks]
        rerank_score = sum(r_scores) / len(r_scores)
        
        # 3. Citation Coverage (more lenient - check for any reference to source)
        synthesis = state.get("synthesis", "")
        cited = 0
        for c in chunks:
            # Check multiple citation patterns
            filename_base = c["filename"].split('.')[0]  # Without extension
            if (f"chunk {c['chunk_index'] + 1}" in synthesis.lower() or 
                c["filename"] in synthesis or 
                filename_base in synthesis or
                "source" in synthesis.lower()):  # Generic source mention
                cited += 1
        citation_coverage = cited / len(chunks) if chunks else 0
        # Boost citation coverage if synthesis is substantial
        if len(synthesis) > 200 and citation_coverage > 0:
            citation_coverage = min(1.0, citation_coverage * 1.2)
        
        # 4. Weighted combination (retrieval quality matters most)
        # Weights: 50% retrieval, 30% reranker, 20% citation
        confidence_decimal = (
            retrieval_sim * 0.50 + 
            rerank_score * 0.30 + 
            citation_coverage * 0.20
        )
        
        # Apply a slight boost for having multiple high-quality chunks
        if len(chunks) >= 5 and avg_sim > 0.5:
            confidence_decimal = confidence_decimal * 1.05  # Reduced from 1.1 to 1.05
        
        # CRITICAL: Cap between 0.0 and 1.0 (database stores as 0-1 decimal)
        confidence_decimal = min(1.0, max(0.0, round(confidence_decimal, 3)))
        confidence_pct = round(confidence_decimal * 100, 1)
    
    # Format confidence string for display
    conf_str = f"Low ({confidence_pct}%)"
    if confidence_pct > 75:
        conf_str = f"High ({confidence_pct}%)"
    elif confidence_pct >= 50:
        conf_str = f"Medium ({confidence_pct}%)"
        
    final_answer = f"{state['synthesis']}\n\nConfidence:\n{conf_str}"
    
    # Return decimal for database storage (0-1)
    return {"confidence": confidence_decimal, "final_answer": final_answer}


def build_graph():
    workflow = StateGraph(AgentState)
    
    workflow.add_node("retrieve", retrieve_node)
    workflow.add_node("rerank", rerank_node)
    workflow.add_node("research", research_node)
    workflow.add_node("fact_check", fact_check_node)
    workflow.add_node("confidence_calc", confidence_node)
    
    workflow.set_entry_point("retrieve")
    workflow.add_edge("retrieve", "rerank")
    workflow.add_edge("rerank", "research")
    workflow.add_edge("research", "fact_check")
    workflow.add_edge("fact_check", "confidence_calc")
    workflow.add_edge("confidence_calc", END)
    
    return workflow.compile()


_agent_graph = None

def get_agent_graph():
    global _agent_graph
    if _agent_graph is None:
        _agent_graph = build_graph()
    return _agent_graph
