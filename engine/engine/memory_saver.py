"""Memory-saver mode utilities for low-RAM systems.

Implements memory optimization strategies for systems with limited RAM (4GB or less).
"""

import logging
import psutil
from typing import Optional

logger = logging.getLogger(__name__)


def get_available_ram_gb() -> float:
    """Get available RAM in GB."""
    return psutil.virtual_memory().available / (1024**3)


def detect_system_memory_profile() -> dict:
    """Detect available memory and recommend optimization settings.
    
    Returns:
        {
            'total_ram_gb': float,
            'available_ram_gb': float,
            'should_enable_memory_saver': bool,
            'recommended_model_size': str,  # 'base', 'small', 'medium'
            'recommended_settings': dict,
        }
    """
    total_ram = psutil.virtual_memory().total / (1024**3)
    available_ram = psutil.virtual_memory().available / (1024**3)
    
    # Determine if memory-saver should be enabled
    # Enable if total RAM <= 6GB (leaves room for OS and other apps)
    should_enable = total_ram <= 6
    
    # Recommend model size based on available RAM
    if available_ram < 2:  # < 2GB available
        recommended_model = "base"
    elif available_ram < 3:  # < 3GB available
        recommended_model = "base"
    else:
        recommended_model = "small"
    
    recommended_settings = {
        "memory_saver_mode": should_enable,
        "model_size": recommended_model,
        "rephrase_enabled": available_ram >= 3,  # LLM needs ~800MB
        "denoising": False,  # Expensive, disable by default
        "keep_raw_audio": False,  # Save disk space
        "keep_processed_audio": True,
    }
    
    return {
        "total_ram_gb": round(total_ram, 1),
        "available_ram_gb": round(available_ram, 1),
        "should_enable_memory_saver": should_enable,
        "recommended_model_size": recommended_model,
        "recommended_settings": recommended_settings,
    }


def validate_memory_for_rephrase() -> tuple[bool, Optional[str]]:
    """Check if system has enough memory to safely rephrase.
    
    Returns:
        (can_rephrase: bool, warning_message: Optional[str])
        
    Rephrase requires ~800MB+ for LLM model.
    """
    available = get_available_ram_gb()
    
    if available < 1:
        return False, "Insufficient memory for rephrase (need 1GB, have {:.1f}GB)".format(available)
    elif available < 1.5:
        return True, "Memory tight for rephrase - may be slow (have {:.1f}GB)".format(available)
    else:
        return True, None


def should_chunk_audio(duration_seconds: float, memory_saver_mode: bool) -> tuple[bool, int]:
    """Determine if audio should be processed in chunks.
    
    Args:
        duration_seconds: Total audio duration
        memory_saver_mode: Whether memory-saver mode is enabled
        
    Returns:
        (should_chunk: bool, chunk_duration_seconds: int)
        
    Chunk strategy:
    - Normal: < 30 min = no chunks (efficient)
    - Normal: >= 30 min = 10 min chunks
    - Memory-saver: < 15 min = no chunks
    - Memory-saver: >= 15 min = 5 min chunks
    """
    if memory_saver_mode:
        if duration_seconds > 15 * 60:  # > 15 min
            return True, 300  # 5-min chunks
        else:
            return False, 300
    else:
        if duration_seconds > 30 * 60:  # > 30 min
            return True, 600  # 10-min chunks
        else:
            return False, 600


def get_memory_saver_mode_info() -> str:
    """Get human-readable memory-saver mode status."""
    profile = detect_system_memory_profile()
    
    status = (
        f"System Memory Profile:\n"
        f"  Total RAM: {profile['total_ram_gb']}GB\n"
        f"  Available: {profile['available_ram_gb']}GB\n"
        f"  Memory Saver: {'✓ ENABLED' if profile['should_enable_memory_saver'] else '✗ Disabled'}\n"
        f"  Recommended Model: {profile['recommended_model_size']}\n"
    )
    
    if profile['should_enable_memory_saver']:
        status += (
            f"  Memory Saver Optimizations:\n"
            f"    - Model size capped at 'base' (300MB)\n"
            f"    - Rephrase: {'Enabled' if profile['recommended_settings']['rephrase_enabled'] else 'Disabled'}\n"
            f"    - Raw audio: {'Kept' if profile['recommended_settings']['keep_raw_audio'] else 'Deleted'}\n"
            f"    - Denoising: {'Enabled' if profile['recommended_settings']['denoising'] else 'Disabled'}\n"
        )
    
    return status


# Integration point: Call detect_system_memory_profile() at startup
# to auto-suggest memory-saver settings to users on 4GB systems
