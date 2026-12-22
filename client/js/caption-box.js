// Preview and caption box for a burnt-in session. The box and text size are
// edited as a draft over the live picture; Apply puts them on air.

// Text metrics, matching EgressPipeline in server/microcaption/io/egress.py.
const CHAR_W=0.14, ROW_H=0.0025*100*16/9, MIN_CHARS=12, SIZES=[10,32];
const SAMPLE='Captions will appear here, at this size, and roll up as people speak. '.repeat(12).split(' ');

const clamp=(v,lo,hi)=>Math.max(lo,Math.min(hi,v));
const minBox=size=>({w:CHAR_W*size*MIN_CHARS,h:ROW_H*size});

function fitStyle(st){
  const size=clamp(st.size,...SIZES), min=minBox(size);
  const w=clamp(st.w,min.w,100), h=clamp(st.h,min.h,100);
  return {size,w,h,x:clamp(st.x,0,100-w),y:clamp(st.y,0,100-h)};
}

function sampleText({size,w,h}){
  const chars=Math.floor(w/(CHAR_W*size)+.01), rows=Math.max(1,Math.floor(h/(ROW_H*size)+.01));
  const lines=[''];
  for(const word of SAMPLE){
    const line=lines[lines.length-1];
    if(!line)lines[lines.length-1]=word;
    else if(line.length+1+word.length<=chars)lines[lines.length-1]=line+' '+word;
    else if(lines.length===rows)break;
    else lines.push(word);
  }
  return lines.join('\n');
}

class CaptionEditor{
  constructor(id,style){
    this.id=id; this.live=style; this.draft=null; this.onScreen=false;
    this.el=document.createElement('div');
    this.el.className='cap-edit';
    this.el.innerHTML=`<div class="cap-preview">
  <img alt="Live picture" hidden><div class="cap-wait">The preview appears a few seconds after the feed starts.</div>
  <div class="cap-box" tabindex="0" role="group" aria-label="Caption box. Arrow keys move it."><span class="cap-sample"></span>
    <i data-c="nw"></i><i data-c="ne"></i><i data-c="sw"></i><i data-c="se"></i></div>
</div>
<div class="cap-tools"><span>Text size <b class="cap-size"></b></span>
  <button type="button" data-size="-1" title="Smaller">A&minus;</button>
  <button type="button" data-size="1" title="Larger">A+</button>
  <button type="button" class="cap-apply">Apply</button>
  <button type="button" class="cap-cancel">Cancel</button>
  <span class="cap-note" role="status"></span></div>`;
    const $=q=>this.el.querySelector(q);
    this.img=$('img'); this.wait=$('.cap-wait'); this.box=$('.cap-box'); this.note=$('.cap-note');
    this.el.querySelectorAll('[data-size]').forEach(b=>b.addEventListener('click',()=>
      this.edit({size:this.style.size+Number(b.dataset.size)})));
    $('.cap-apply').addEventListener('click',()=>this.apply());
    $('.cap-cancel').addEventListener('click',()=>{this.draft=null;this.draw();});
    this.box.addEventListener('pointerdown',e=>this.drag(e));
    this.box.addEventListener('keydown',e=>{
      const d={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];
      if(!d)return;
      e.preventDefault();
      this.edit({x:this.style.x+d[0],y:this.style.y+d[1]});
    });
    this.draw();
  }
  get style(){return this.draft||this.live;}

  setLive(style){this.live=style; this.draw();}
  edit(change){this.draft=fitStyle({...this.style,...change}); this.error=''; this.draw();}

  drag(e){
    if(e.button)return;
    e.preventDefault();
    this.box.focus();
    this.box.setPointerCapture(e.pointerId);
    const from={...this.style}, corner=e.target.dataset.c||'', min=minBox(from.size);
    const r=this.box.parentElement.getBoundingClientRect();
    const move=ev=>{
      const dx=(ev.clientX-e.clientX)/r.width*100, dy=(ev.clientY-e.clientY)/r.height*100;
      if(!dx&&!dy&&!this.draft)return;   // a plain click changes nothing
      if(!corner)return this.edit({x:from.x+dx,y:from.y+dy});
      // The opposite corner stays put.
      let {x,y}=from, right=x+from.w, bottom=y+from.h;
      if(corner.includes('w'))x=clamp(x+dx,0,right-min.w); else right=clamp(right+dx,x+min.w,100);
      if(corner.includes('n'))y=clamp(y+dy,0,bottom-min.h); else bottom=clamp(bottom+dy,y+min.h,100);
      this.edit({x,y,w:right-x,h:bottom-y});
    };
    const end=()=>{
      this.box.removeEventListener('pointermove',move);
      this.box.removeEventListener('pointerup',end);
      this.box.removeEventListener('pointercancel',end);
    };
    this.box.addEventListener('pointermove',move);
    this.box.addEventListener('pointerup',end);
    this.box.addEventListener('pointercancel',end);
  }

  async apply(){
    const sent=this.draft;
    if(!sent)return;
    this.error='';
    try{
      const r=await fetch(API+'/api/session/'+this.id+'/caption-style',
        {method:'POST',body:new URLSearchParams(sent)});
      const d=await r.json();
      if(!r.ok)throw new Error(d.error);
      this.live=d;
      if(this.draft===sent)this.draft=null;   // keep edits made meanwhile
      this.draw();
    }catch(e){this.error='Could not apply: '+e.message; this.draw();}
  }

  async refreshPreview(){
    if(this.loading||!this.el.isConnected||document.hidden)return;
    this.loading=true;
    try{
      const r=await fetch(API+'/api/session/'+this.id+'/preview.jpg');
      if(!r.ok)return;
      const url=URL.createObjectURL(await r.blob()), old=this.img.src;
      this.img.src=url;
      await this.img.decode();
      if(old)URL.revokeObjectURL(old);
      this.img.hidden=false; this.wait.hidden=true;
      this.onScreen=r.headers.get('X-Captions-On-Screen')==='1';
      this.draw();
    }catch(e){/* next tick retries */}
    finally{this.loading=false;}
  }

  draw(){
    const st=this.style;
    Object.assign(this.box.style,{left:st.x+'%',top:st.y+'%',width:st.w+'%',height:st.h+'%'});
    const sample=this.el.querySelector('.cap-sample');
    sample.style.fontSize=`calc(${st.size} * 0.2148cqw)`;
    sample.textContent=sampleText(st);
    // Real captions show in the picture; the sample stands in while editing or
    // when nobody is speaking.
    sample.hidden=!this.draft&&this.onScreen;
    this.el.querySelector('.cap-size').textContent=st.size;
    this.el.classList.toggle('draft',!!this.draft);
    this.note.textContent=this.draft?this.error||'Not on air yet'
      :'Drag the box to move it, or a corner to resize it. Apply also saves it for next time.';
  }
}

// One editor per session, kept across card redraws so a draft is never lost.
const _editors={};
function syncEditor(card,s){
  if(!s.caption_style||s.status==='ended'){
    _editors[s.id]?.el.remove();
    delete _editors[s.id];
    return;
  }
  const ed=_editors[s.id]||(_editors[s.id]=new CaptionEditor(s.id,s.caption_style));
  if(!card.contains(ed.el))card.querySelector('.card-footer').before(ed.el);
  ed.setLive(s.caption_style);
}
setInterval(()=>Object.values(_editors).forEach(ed=>ed.refreshPreview()),1000);
