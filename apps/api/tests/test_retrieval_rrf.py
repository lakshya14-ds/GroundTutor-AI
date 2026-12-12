"""Offline RRF fusion math over ranked chunk UUIDs."""

from uuid import UUID

import pytest

from app.retrieval.search import reciprocal_rank_fusion

A = UUID("00000000-0000-4000-8000-00000000000a")
B = UUID("00000000-0000-4000-8000-00000000000b")
C = UUID("00000000-0000-4000-8000-00000000000c")


def test_overlapping_hits_outrank_single_channel_hits():
    fused = reciprocal_rank_fusion([[A, B], [B, C]], k=60, top_n=8)
    assert [item.chunk_id for item in fused] == [B, A, C]
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)
    assert fused[0].ranks == (2, 1)
    assert fused[1].ranks == (1, None)
    assert fused[2].ranks == (None, 2)


def test_single_channel_empty_channel_and_ties():
    assert [item.chunk_id for item in reciprocal_rank_fusion([[A, B]])] == [A, B]
    assert reciprocal_rank_fusion([[], []]) == []
    assert [item.chunk_id for item in reciprocal_rank_fusion([[], [B, A]])] == [B, A]
    tied = reciprocal_rank_fusion([[B], [A]])
    assert tied[0].score == tied[1].score
    assert [item.chunk_id for item in tied] == sorted([A, B], key=str)


def test_top_n_caps_and_k_validates():
    fused = reciprocal_rank_fusion([[A, B, C]], top_n=2)
    assert [item.chunk_id for item in fused] == [A, B]
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([[A]], k=0)
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([[A]], top_n=0)
