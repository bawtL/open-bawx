#!/usr/bin/env python3
"""End-to-end smoke test — runs all tools and prints results."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import memory_search, identity_recall, memory_context, session_start


def main():
    print("=" * 60)
    print("SMOKE TEST: cognitive-core")
    print("=" * 60)

    print("\n1. memory_search")
    results = memory_search(query="knowledge pipeline architecture")
    print(f"   Results: {len(results)}")
    for r in results[:2]:
        print(f"   [{r['similarity']}] {r['topic']}")

    print("\n2. identity_recall")
    result = identity_recall(person_id=1)
    print(f"   Person: {result['person']}")
    print(f"   Observations: {result['observation_count']}")
    print(f"   Relationships: {result['relationship_count']}")

    print("\n3. memory_context")
    ctx = memory_context(topic="Aegis architecture")
    print(f"   Topic: {ctx['topic']}")
    print(f"   Segments: {ctx['stats']['total_matching_segments']}")

    print("\n4. session_start (no topic hint)")
    briefing = session_start(person_id=1)
    print(f"   Person: {briefing['person']}")
    print(f"   Date: {briefing['briefing_date']}")
    print(f"   Recent conversations: {len(briefing['recent_conversations'])}")
    print(f"   Observations: {len(briefing['identity']['key_observations'])}")
    print(f"   Relationships: {len(briefing['identity']['relationship'])}")
    print(f"   Own thoughts: {len(briefing['own_recent_thoughts'])}")
    print(f"   Topic context: {briefing['topic_context']}")

    print("\n5. session_start (with topic hint)")
    briefing2 = session_start(person_id=1, topic_hint="cognitive architecture")
    tc = briefing2["topic_context"] or []
    print(f"   Topic context items: {len(tc)}")
    if tc:
        t = tc[0]
        print(f"   Top: [{t['similarity']}] {t['topic']}")

    print("\n" + "=" * 60)
    print("ALL SMOKE TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":
    main()
