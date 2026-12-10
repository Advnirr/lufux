"""Assemble a BCD from bcd_logic primitives, for the QEMU oracle."""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import bcd_logic as B


def build(entries, default_guid, timeout=30, bootmgr_device=None):
    """entries: [(guid, description, device_blob, osdevice_blob)]"""
    return B.build_bcd_entries(
        entries,
        default_guid,
        timeout=timeout,
        bootmgr_device=bootmgr_device,
    )
