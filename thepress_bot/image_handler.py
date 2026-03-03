import os
import uuid
import httpx
from PIL import Image, ImageChops
from bs4 import BeautifulSoup
from config import config, UPLOADS_DIR
from dotenv import load_dotenv

# Load .env variables
load_dotenv()
HF_TOKEN = os.getenv("HF_TOKEN")

if not os.path.exists(UPLOADS_DIR):
    os.makedirs(UPLOADS_DIR)

from utils import log, retry

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_IMAGE_SIZE = 5 * 1024 * 1024  # 5 MB


def optimize_image(image_path: str) -> str | None:
    """Resizes, crops edges to remove watermarks, and compresses the image for WordPress SEO."""
    try:
        with Image.open(image_path) as img:
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            
            # Smart Crop (Removes 5% from all sides to eliminate standard watermarks/logos)
            crop_pct = getattr(config, 'IMAGE_CROP_PCT', 5) / 100.0
            if crop_pct > 0:
                w, h = img.size
                left = int(w * crop_pct)
                top = int(h * crop_pct)
                right = w - int(w * crop_pct)
                bottom = h - int(h * crop_pct)
                img = img.crop((left, top, right, bottom))
            
            # Resize for Web (Max width 1200px)
            max_width = 1200
            if img.width > max_width:
                ratio = max_width / float(img.width)
                new_height = int((float(img.height) * float(ratio)))
                img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)
                
            optimized_path = f"{os.path.splitext(image_path)[0]}_opt.jpg"
            img.save(optimized_path, "JPEG", quality=85, optimize=True)

        # Do not delete original here, we do it in get_image or if it's separate
        log.info(f"Image processed & optimized successfully: {optimized_path}")
        return optimized_path
    except Exception as e:
        log.warning(f"Image optimization failed: {e}. Using original.")
        return image_path

async def _download_image(url: str, save_path: str) -> bool:
    if not url or not url.startswith('http'): return False
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=15.0, headers={"User-Agent": config.USER_AGENT}) as client:
            response = await client.get(url)
            response.raise_for_status()
            if len(response.content) < 5000: return False
            with open(save_path, "wb") as f: f.write(response.content)
            return True
    except Exception as exc:
        log.warning(f"Image download failed for {url}: {exc}")
        return False

async def _fast_html_search(query: str) -> str | None:
    try:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        search_url = f"https://html.duckduckgo.com/html/?q={query.replace(' ', '+')}+image+high+quality+news+-logo"
        async with httpx.AsyncClient(timeout=15.0, headers=headers) as client:
            resp = await client.get(search_url)
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, 'html.parser')
                for a in soup.find_all('a', href=True):
                    href = a['href']
                    if ('.jpg' in href.lower() or '.png' in href.lower()) and 'http' in href:
                        return href
    except: pass
    return None

import asyncio
from gradio_client import Client, handle_file

async def process_image_with_flux(image_path: str, prompt: str) -> str:
    """
    Step-by-step processing with FLUX.2 [Klein] 9B via Gradio Client.
    """
    if not HF_TOKEN:
        log.warning("No HF_TOKEN found in .env. Skipping FLUX processing.")
        return image_path
        
    log.info(f"Starting FLUX.2 API processing for: {image_path}")
    
    try:
        # Run in a separate thread to avoid blocking the event loop
        def _run_flux():
            # Restore the original parameters because the custom HuggingFace Space API actually expects
            # `input_images` with api_name="/generate" for image-to-image transformation.
            client = Client("black-forest-labs/FLUX.2-klein-9B", token=HF_TOKEN)
            result = client.predict(
                prompt=f"Remove all logos, watermarks, and news website text. {prompt}. Strictly preserve people's faces, clothing, and the original journalistic context.",
                input_images=[handle_file(image_path)],
                mode_choice="Distilled (4 steps)",
                seed=0,
                randomize_seed=True,
                width=1024,
                height=1024,
                num_inference_steps=4,
                guidance_scale=1.0,
                prompt_upsampling=False,
                api_name="/generate"
            )
            return result
            
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _run_flux)
        
        # The Gradio API returns a tuple: (result_image_dict, seed)
        # where result_image_dict is dict(path: str, url: str, ...)
        res_path = None

        if result:
            # Handle tuple response (standard for this space: (dict, float))
            if isinstance(result, tuple) and len(result) > 0:
                img_data = result[0]
                if isinstance(img_data, dict) and 'path' in img_data:
                    res_path = img_data['path']
                elif isinstance(img_data, str):
                    res_path = img_data
            # Handle list response (just in case)
            elif isinstance(result, list) and len(result) > 0:
                img_data = result[0]
                if isinstance(img_data, dict) and 'path' in img_data:
                    res_path = img_data['path']
                elif isinstance(img_data, str):
                    res_path = img_data
            # Handle direct dictionary response
            elif isinstance(result, dict) and 'path' in result:
                res_path = result['path']
            # Handle string response (direct filepath)
            elif isinstance(result, str):
                res_path = result
                
        if res_path and os.path.exists(res_path):
            new_filename = f"flux_{os.path.basename(image_path)}"
            new_path = os.path.join(UPLOADS_DIR, new_filename)
            import shutil
            shutil.copy(res_path, new_path)
            log.info(f"FLUX processing successful: {new_path}")
            return new_path
        else:
            log.warning(f"FLUX returned an unexpected format or unreadable path: {result}")

    except Exception as e:
        log.error(f"FLUX.2 processing failed: {e}")
            
    return image_path

@retry(attempts=2, delay=2.0)
async def get_image(image_url: str | None, search_query: str) -> str | None:
    unique_filename = f"img_{uuid.uuid4().hex[:12]}.jpg"
    image_path = os.path.join(UPLOADS_DIR, unique_filename)
    final_path = None

    if image_url and await _download_image(image_url, image_path):
        final_path = image_path
    else:
        fallback_url = await _fast_html_search(search_query)
        if fallback_url and await _download_image(fallback_url, image_path):
            final_path = image_path

    if not final_path:
        log.warning("Could not find any suitable image")
        return None

    # FLUX AI Processing (Removes logos/text)
    clean_path = await process_image_with_flux(final_path, search_query)
    
    # Final Optimization and Crop
    opt_path = optimize_image(clean_path)
    
    # Cleanup intermediate files if they are different from opt_path
    if final_path and os.path.exists(final_path) and final_path != opt_path and final_path != clean_path:
        try: os.remove(final_path)
        except: pass
        
    return opt_path
