import frappe
import torch
import argparse
import re
import sys
import os
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO

# Add argparse.Namespace to safe globals
torch.serialization.add_safe_globals([argparse.Namespace])

# Global engine variables - will be initialized lazily
_engine_basic = None
_engine_advanced = None
_initialization_lock = False

def safe_init_engine(lang="ml", beam_width=15, rescore=False, max_retries=3):
    """Safely initialize XlitEngine with error handling and output redirection"""
    global _initialization_lock
    
    if _initialization_lock:
        frappe.throw("Engine initialization already in progress")
        
    _initialization_lock = True
    
    try:
        from ai4bharat.transliteration import XlitEngine
        
        for attempt in range(max_retries):
            try:
                # Redirect stdout and stderr to prevent broken pipe issues
                stdout_buffer = StringIO()
                stderr_buffer = StringIO()
                
                with redirect_stdout(stdout_buffer), redirect_stderr(stderr_buffer):
                    # Set environment variables to suppress verbose output
                    old_env = {}
                    suppress_vars = ['PYTHONUNBUFFERED', 'CUDA_LAUNCH_BLOCKING']
                    for var in suppress_vars:
                        old_env[var] = os.environ.get(var)
                        os.environ[var] = '0'
                    
                    try:
                        engine = XlitEngine(lang, beam_width=beam_width, rescore=rescore)
                        frappe.log_error(f"Successfully initialized XlitEngine on attempt {attempt + 1}")
                        return engine
                    finally:
                        # Restore environment variables
                        for var, value in old_env.items():
                            if value is None:
                                os.environ.pop(var, None)
                            else:
                                os.environ[var] = value
                                
            except BrokenPipeError as e:
                frappe.log_error(f"BrokenPipeError on attempt {attempt + 1}: {str(e)}")
                if attempt == max_retries - 1:
                    raise
                import time
                time.sleep(1)  # Wait before retry
                
            except Exception as e:
                frappe.log_error(f"Engine initialization error on attempt {attempt + 1}: {str(e)}")
                if attempt == max_retries - 1:
                    raise
                import time
                time.sleep(1)
                
    finally:
        _initialization_lock = False
        
    frappe.throw("Failed to initialize XlitEngine after all retries")

def get_basic_engine():
    """Lazy initialization of basic engine"""
    global _engine_basic
    if _engine_basic is None:
        try:
            _engine_basic = safe_init_engine("ml", beam_width=15, rescore=False)
        except Exception as e:
            frappe.log_error(f"Failed to initialize basic engine: {str(e)}")
            frappe.throw(f"Transliteration service unavailable: {str(e)}")
    return _engine_basic

def get_advanced_engine():
    """Lazy initialization of advanced engine"""
    global _engine_advanced
    if _engine_advanced is None:
        try:
            _engine_advanced = safe_init_engine("ml", beam_width=20, rescore=True)
        except Exception as e:
            frappe.log_error(f"Failed to initialize advanced engine: {str(e)}")
            # Fall back to basic engine
            return get_basic_engine()
    return _engine_advanced

def preprocess_name(name: str) -> str:
    """Clean name for phonetic transliteration"""
    if not name:
        return ""
    name = name.lower().strip()
    # Remove special characters except spaces and hyphens
    name = re.sub(r'[^a-zA-Z\s\-]', '', name)
    return name

def generate_phonetic_variations(word: str) -> list:
    """Generate phonetic variations of the input word for transliteration"""
    if not word:
        return []
        
    variations = [word]
    
    # Common phonetic variations in pronunciation
    phonetic_maps = [
        {'a': 'aa', 'i': 'ee', 'u': 'oo', 'e': 'ae', 'o': 'au'},
        {'aa': 'a', 'ee': 'i', 'oo': 'u', 'ae': 'e', 'au': 'o'},
        {'ph': 'f', 'gh': 'g', 'ch': 'sh', 'th': 'dh'},
        {'ck': 'k', 'qu': 'kw', 'x': 'ks'},
        {'ll': 'l', 'nn': 'n', 'mm': 'm', 'ss': 's', 'tt': 't'},
        {'l': 'll', 'n': 'nn', 'm': 'mm', 's': 'ss', 't': 'tt'},
        {'b': 'p', 'p': 'b', 'd': 't', 't': 'd', 'g': 'k', 'k': 'g'},
        {'v': 'w', 'w': 'v', 'j': 'y', 'y': 'j'},
        {'k': 'kh', 'g': 'gh', 't': 'th', 'd': 'dh', 'p': 'ph', 'b': 'bh'},
        {'y': 'i', 'i': 'y', 'ie': 'y', 'y': 'ie'}
    ]
    
    for phone_map in phonetic_maps:
        for original, replacement in phone_map.items():
            if original in word:
                variant = word.replace(original, replacement)
                if variant != word and variant not in variations:
                    variations.append(variant)
    
    return variations

def transliterate_single_word_safe(word: str, engine, target_count: int = 5):
    """Safely transliterate a single word with comprehensive error handling"""
    if not word or not word.strip():
        return [""] * target_count
        
    processed_word = preprocess_name(word)
    if not processed_word:
        return [word] * target_count
        
    candidates = []
    
    try:
        # Primary transliteration attempt
        try:
            out = engine.translit_word(processed_word, topk=target_count * 2)
            primary_candidates = out.get("ml", []) if out else []
            
            for candidate in primary_candidates:
                if candidate and candidate.strip() and candidate not in candidates:
                    candidates.append(candidate.strip())
        except Exception as e:
            frappe.log_error(f"Primary transliteration failed for '{word}': {str(e)}")
        
        # If we don't have enough candidates, try phonetic variations
        if len(candidates) < target_count:
            try:
                phonetic_vars = generate_phonetic_variations(processed_word)
                for variant in phonetic_vars:
                    if len(candidates) >= target_count:
                        break
                    try:
                        var_out = engine.translit_word(variant, topk=3)
                        var_candidates = var_out.get("ml", []) if var_out else []
                        for candidate in var_candidates:
                            if candidate and candidate.strip() and candidate not in candidates:
                                candidates.append(candidate.strip())
                                if len(candidates) >= target_count:
                                    break
                    except:
                        continue
            except Exception as e:
                frappe.log_error(f"Phonetic variation transliteration failed for '{word}': {str(e)}")
        
        # Fill remaining slots with duplicates or original word
        while len(candidates) < target_count:
            if candidates:
                candidates.append(candidates[0])
            else:
                candidates.append(processed_word or word)
        
        return candidates[:target_count]
        
    except Exception as e:
        frappe.log_error(f"Complete transliteration failure for '{word}': {str(e)}")
        return [processed_word or word] * target_count

@frappe.whitelist()
def transliterate_name(name: str, topk: int = 5, use_advanced: bool = False):
    """Main transliteration function with comprehensive error handling"""
    try:
        # Input validation
        if not name or not str(name).strip():
            return {
                "original": name or "",
                "transliterated": "",
                "candidates": [],
                "error": "Empty name provided"
            }
        
        name = str(name).strip()
        topk = max(1, min(int(topk or 5), 10))  # Limit topk to reasonable range
        
        # Get appropriate engine
        try:
            if use_advanced:
                engine = get_advanced_engine()
                method_suffix = "advanced"
            else:
                engine = get_basic_engine()
                method_suffix = "basic"
        except Exception as e:
            return {
                "original": name,
                "transliterated": name,
                "candidates": [name] * topk,
                "error": f"Engine initialization failed: {str(e)}"
            }
        
        # Process single word vs multi-word names
        name_parts = name.strip().split()
        
        if len(name_parts) == 1:
            # Single word processing
            candidates = transliterate_single_word_safe(name_parts[0], engine, topk)
            return {
                "original": name,
                "transliterated": candidates[0] if candidates else name,
                "candidates": candidates[:topk],
                "method": f"phonetic_{method_suffix}"
            }
        else:
            # Multi-word processing
            try:
                part_candidates = []
                for part in name_parts:
                    if part.strip():  # Skip empty parts
                        part_vars = transliterate_single_word_safe(part.strip(), engine, 3)
                        part_candidates.append(part_vars)
                
                if not part_candidates:
                    return {
                        "original": name,
                        "transliterated": name,
                        "candidates": [name] * topk,
                        "method": f"phonetic_{method_suffix}"
                    }
                
                # Generate combinations
                combinations = []
                
                # Simple combinations first
                for i in range(min(3, len(part_candidates[0]) if part_candidates else 0)):
                    combination_parts = []
                    for part_vars in part_candidates:
                        if i < len(part_vars) and part_vars[i]:
                            combination_parts.append(part_vars[i])
                        elif part_vars:
                            combination_parts.append(part_vars[0])
                    
                    if combination_parts:
                        combination = " ".join(combination_parts)
                        if combination and combination not in combinations:
                            combinations.append(combination)
                
                # Cross combinations if needed
                if len(combinations) < topk and len(part_candidates) >= 2:
                    try:
                        from itertools import product
                        limited_parts = [part[:2] for part in part_candidates if part]
                        if limited_parts:
                            for combo in product(*limited_parts):
                                if combo and all(c for c in combo):  # Ensure no empty parts
                                    full_combo = " ".join(combo)
                                    if full_combo not in combinations:
                                        combinations.append(full_combo)
                                        if len(combinations) >= topk:
                                            break
                    except Exception as e:
                        frappe.log_error(f"Cross combination generation failed: {str(e)}")
                
                # Fill remaining slots
                while len(combinations) < topk:
                    if combinations:
                        combinations.append(combinations[0])
                    else:
                        combinations.append(name)
                
                return {
                    "original": name,
                    "transliterated": combinations[0] if combinations else name,
                    "candidates": combinations[:topk],
                    "method": f"phonetic_{method_suffix}"
                }
                
            except Exception as e:
                frappe.log_error(f"Multi-word processing failed for '{name}': {str(e)}")
                return {
                    "original": name,
                    "transliterated": name,
                    "candidates": [name] * topk,
                    "error": f"Multi-word processing failed: {str(e)}"
                }
    
    except Exception as e:
        frappe.log_error(f"Complete transliteration failure for '{name}': {str(e)}")
        return {
            "original": name or "",
            "transliterated": name or "",
            "candidates": [name or ""] * topk,
            "error": f"Transliteration failed: {str(e)}"
        }

@frappe.whitelist()
def transliterate_name_smart(name: str):
    """Smart transliteration that tries basic first, then advanced if needed"""
    try:
        # Try basic first
        basic_result = transliterate_name(name, topk=5, use_advanced=False)
        
        # Check if we have good diversity
        candidates = basic_result.get("candidates", [])
        unique_candidates = len(set(c for c in candidates if c))
        
        if unique_candidates >= 3 or basic_result.get("error"):
            return basic_result
        
        # Try advanced if basic didn't provide enough diversity
        try:
            advanced_result = transliterate_name(name, topk=5, use_advanced=True)
            advanced_result["method"] = "phonetic_smart_hybrid"
            return advanced_result
        except Exception as e:
            basic_result["fallback_reason"] = str(e)
            return basic_result
            
    except Exception as e:
        frappe.log_error(f"Smart transliteration failed for '{name}': {str(e)}")
        return {
            "original": name or "",
            "transliterated": name or "",
            "candidates": [name or ""] * 5,
            "error": f"Smart transliteration failed: {str(e)}"
        }

@frappe.whitelist()
def batch_transliterate_names(names: list, use_advanced: bool = False):
    """Batch transliteration with error handling for each name"""
    if not names or not isinstance(names, list):
        return {"results": [], "total": 0, "error": "Invalid names list"}
    
    results = []
    for name in names:
        try:
            result = transliterate_name(name, topk=5, use_advanced=use_advanced)
            results.append(result)
        except Exception as e:
            frappe.log_error(f"Batch transliteration failed for name '{name}': {str(e)}")
            results.append({
                "original": name or "",
                "transliterated": name or "",
                "candidates": [name or ""] * 5,
                "error": str(e)
            })
    
    return {"results": results, "total": len(names)}

@frappe.whitelist()
def test_phonetic_transliteration(test_names: list = None):
    """Test function with error handling"""
    try:
        if not test_names:
            test_names = ["John", "Mary", "Priya", "Ravi", "Abdul"]
        
        results = []
        for name in test_names:
            try:
                result = transliterate_name_smart(name)
                candidates = result.get("candidates", [])
                results.append({
                    "name": name,
                    "candidate_count": len(candidates),
                    "candidates": candidates,
                    "unique_count": len(set(c for c in candidates if c)),
                    "error": result.get("error")
                })
            except Exception as e:
                results.append({
                    "name": name,
                    "candidate_count": 0,
                    "candidates": [],
                    "unique_count": 0,
                    "error": str(e)
                })
        
        return results
        
    except Exception as e:
        frappe.log_error(f"Test function failed: {str(e)}")
        return {"error": str(e)}

@frappe.whitelist()
def health_check():
    """Health check endpoint to verify service status"""
    try:
        # Try to initialize basic engine
        engine = get_basic_engine()
        
        # Test with a simple word
        result = transliterate_name("test", topk=1, use_advanced=False)
        
        return {
            "status": "healthy",
            "engine_initialized": engine is not None,
            "test_result": result.get("transliterated", ""),
            "timestamp": frappe.utils.now()
        }
    except Exception as e:
        return {
            "status": "unhealthy",
            "error": str(e),
            "timestamp": frappe.utils.now()
        }
