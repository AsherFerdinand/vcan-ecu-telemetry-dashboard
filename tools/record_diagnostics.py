"""Capture genuine v0.5 interactions. Optional Playwright + Chromium + FFmpeg.

Raw browser video stays in the requested external directory. No injected data or
DOM replacement. Refuses to overwrite final assets. Start Streamlit separately.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import shutil
import time
from playwright.sync_api import sync_playwright


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    parser.add_argument('--ffmpeg',default='ffmpeg')
    parser.add_argument('--ffprobe',default='ffprobe')
    parser.add_argument('--url',default='http://localhost:8501')
    parser.add_argument('--raw-dir',type=Path,required=True)
    parser.add_argument('--screenshot',type=Path,required=True)
    parser.add_argument('--gif',type=Path,required=True)
    args=parser.parse_args()
    manifest=args.gif.with_suffix('.json')
    if any(p.exists() for p in (args.screenshot,args.gif,manifest)):raise FileExistsError('capture output already exists')
    args.raw_dir.mkdir(parents=True,exist_ok=True)
    args.screenshot.parent.mkdir(parents=True,exist_ok=True);args.gif.parent.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=args.chromium,headless=True,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1120,'height':960},record_video_dir=str(args.raw_dir),record_video_size={'width':1120,'height':960})
        page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(args.url);page.get_by_text('Diagnostics',exact=True).click()
        page.get_by_role('combobox',name='Injected scenario').click()
        page.get_by_role('option',name='spike',exact=True).click()
        page.get_by_text('Apply explicit engineering bounds',exact=True).click()
        page.get_by_role('button',name='Run diagnostics',exact=True).click()
        page.get_by_role('tab',name='Signal investigation',exact=True).wait_for(timeout=60000)
        page.get_by_role('tab',name='Signal investigation',exact=True).click()
        page.locator('[data-testid="stVegaLiteChart"]').first.wait_for()
        page.get_by_role('tab',name='Signal investigation').evaluate('(element)=>element.scrollIntoView({block:"start"})')
        page.wait_for_timeout(1200)
        if page.locator('[data-testid="stException"]').count() or errors:raise RuntimeError(errors or 'Streamlit exception')
        page.screenshot(path=str(args.screenshot),type='jpeg',quality=82)
        page.wait_for_timeout(1200)
        page.get_by_role('tab',name='Method comparison',exact=True).click();page.wait_for_timeout(2000)
        page.get_by_role('tab',name='Diagnostic timeline',exact=True).click();page.wait_for_timeout(2000)
        video=page.video
        context.close();raw=Path(video.path());browser.close()
    # Show the final nine seconds of the actual recording, no synthetic frames.
    probe=json.loads(subprocess.check_output([args.ffprobe,'-v','error','-show_format','-of','json',str(raw)],text=True))
    duration=float(probe['format']['duration']);start=max(0,duration-9)
    subprocess.run([args.ffmpeg,'-v','error','-ss',str(start),'-i',str(raw),'-vf',
        'fps=6,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4',
        '-loop','0',str(args.gif)],check=True)
    from PIL import Image
    with Image.open(args.gif) as im:
        frames=im.n_frames;milliseconds=0
        for i in range(frames):im.seek(i);im.load();milliseconds+=im.info.get('duration',0)
    def info(path):return {'name':path.name,'bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    output={'schema':'vcan-diagnostics-capture-1','application_version':'0.5.0',
            'capture':'Actual headless Chromium Streamlit interactions, unmodified UI. Light theme. Synthetic spike, engineering bounds enabled.',
            'raw_video':info(raw),'screenshot':info(args.screenshot),'gif':info(args.gif),
            'gif_frames':frames,'gif_duration_ms':milliseconds,'trim_start_s':start,
            'viewport':{'width':1120,'height':960},'git_revision':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
            'working_tree_at_capture':'application and recorder committed; documentation and evidence pending',
            'browser_errors':errors}
    manifest.write_text(json.dumps(output,indent=2)+'\n')
    from can_lab.artifacts import format_size
    print(json.dumps({'screenshot':format_size(args.screenshot.stat().st_size),'gif':format_size(args.gif.stat().st_size),'frames':frames,'duration_s':milliseconds/1000}))

if __name__=='__main__':main()
