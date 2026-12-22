# orders/branch_utils.py
"""
Branch matching utilities for G4S (and future carriers).

Matching priority:
  1. city == branch name  (exact, case-insensitive)
  2. subcounty / ward == branch name
  3. county contains branch OR branch contains county keyword
  4. Fuzzy: difflib SequenceMatcher ratio >= 0.6
  5. Fallback: return up to MAX_FALLBACK closest-ratio branches

Always prepend the showroom pickup option.
"""
from __future__ import annotations
import difflib
from decimal import Decimal
from typing import Optional
from django.db.models import Q
from .models import ShippingBranch

SHOWROOM_BRANCH_NAME = "Nairobi"          # branch row that represents the showroom
SHOWROOM_LABEL       = "Showroom Pickup (Nairobi)"
MAX_FALLBACK         = 5                  # how many "nearest" branches to suggest
FUZZY_THRESHOLD      = 0.55              # SequenceMatcher ratio floor


def _normalize(s: str) -> str:
    return s.lower().strip()


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _normalize(a), _normalize(b)).ratio()


def _address_tokens(address: dict) -> list[str]:
    """Extract all meaningful location tokens from the address dict."""
    fields = ['city', 'subcounty', 'ward', 'county']
    tokens = []
    for f in fields:
        val = address.get(f, '') or ''
        val = val.strip()
        if val:
            tokens.append(val)
    return tokens


def calculate_branch_cost(branch, weight_kg: float) -> Decimal:
    """
    Compute final cost for a branch given actual weight.
    Base price covers 0-5 kg; excess charged per kg above 5 kg.
    """
    print(f"Calculating cost for branch '{branch}' with weight {weight_kg} kg")
    base_weight = 5.0
    cost = branch.total
    if weight_kg > base_weight:
        excess = Decimal(str(weight_kg - base_weight))
        cost = cost + (excess * branch.excess_per_kg)
    return cost


def find_matching_branches(shipping_method, address: dict, weight_kg: float = 0):
    """
    Return (exact_branch_or_None, suggested_branches_list).

    `suggested_branches` is a list of dicts:
        {
          'branch': ShippingBranch instance,
          'match_type': 'showroom' | 'exact' | 'fuzzy' | 'fallback',
          'match_score': float,
          'cost': Decimal,
          'is_showroom': bool,
        }
    """

    # Normalize address parts
    county = (address.get("county") or "").strip()
    subcounty = (address.get("subcounty") or "").strip()
    ward = (address.get("ward") or "").strip()
    city = (address.get("city") or "").strip()

    # Match against branch field
    all_branches = list(
        ShippingBranch.objects.filter(
            Q(branch__icontains=county) |
            Q(branch__icontains=subcounty) |
            Q(branch__icontains=ward) |
            Q(branch__icontains=city),
            is_active=True
        ).distinct()
    )


    tokens = _address_tokens(address) if address else []
    results = []
    exact_match = None

    for branch in all_branches:
        bname = branch.branch
        score = 0.0
        match_type = None

        # ── Tier 1: exact city / subcounty / ward match ──
        for token in tokens:
            if _normalize(bname) == _normalize(token):
                score = 1.0
                match_type = 'exact'
                break

        # ── Tier 2: county keyword containment ──
        if not match_type:
            county = _normalize(address.get('county', '') or '')
            if county and (_normalize(bname) in county or county in _normalize(bname)):
                score = 0.85
                match_type = 'county'

        # ── Tier 3: fuzzy across all tokens ──
        if not match_type:
            best = max((_ratio(bname, t) for t in tokens), default=0.0)
            if best >= FUZZY_THRESHOLD:
                score = best
                match_type = 'fuzzy'

        if match_type:
            results.append((score, match_type, branch))
            if match_type == 'exact' and not exact_match:
                exact_match = branch

    # ── Sort matched branches: exact first, then by score desc ──
    results.sort(key=lambda x: (-x[0], x[2].branch))

    # ── Fallback: if nothing matched well, return closest MAX_FALLBACK ──
    if not results:
        scored = []
        for branch in all_branches:
            best = max((_ratio(branch.branch, t) for t in tokens), default=0.0) if tokens else 0.0
            scored.append((best, branch))
        scored.sort(key=lambda x: -x[0])
        results = [(s, 'fallback', b) for s, b in scored[:MAX_FALLBACK]]

    # ── Build output list ──
    seen_ids = set()
    suggested = []

    # Always prepend showroom first
    showroom = ShippingBranch.objects.filter(
        branch__iexact=SHOWROOM_BRANCH_NAME,
        is_active=True
    ).first()
    print(f"Showroom branch found: {showroom}")
    if showroom:
        seen_ids.add(showroom.id)
        suggested.append({
            'branch': showroom,
            'match_type': 'showroom',
            'match_score': 1.0,
            'cost': calculate_branch_cost(showroom, weight_kg),
            'is_showroom': True,
            'label': SHOWROOM_LABEL,
        })

    for score, match_type, branch in results:
        if branch.id in seen_ids:
            continue
        seen_ids.add(branch.id)
        suggested.append({
            'branch': branch,
            'match_type': match_type,
            'match_score': round(score, 3),
            'cost': calculate_branch_cost(branch, weight_kg),
            'is_showroom': False,
            'label': branch.branch,
        })

    return exact_match, suggested