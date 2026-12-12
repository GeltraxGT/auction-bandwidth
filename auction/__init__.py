"""Auction Bandwidth: patience credits, fairness floor, uniform-price auction.

Simulation with simulated credits only -- no real money, no real network.
"""

from .core import Allocation, Auctioneer, CreditLedger, Request

__all__ = ["Request", "Allocation", "CreditLedger", "Auctioneer"]
