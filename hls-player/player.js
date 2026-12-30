// Dynamic HLS player: ?id=hd1
const id=new URLSearchParams(location.search).get("id");
const video=document.getElementById("video"),fb=document.getElementById("fallback"),title=document.getElementById("title"),q=document.getElementById("quality");
const fail=m=>{video.hidden=true;fb.hidden=false;fb.querySelector("p").textContent=m};
if(!id)fail("Link me ?id= missing hai, jaise ?id=hd1");
else fetch("streams.json?t="+Date.now()).then(r=>r.json()).then(streams=>{
 const s=streams[id]; if(!s)return fail("Ye stream id nahi mila: "+id);
 title.textContent=s.title||id; document.title=s.title||id; if(s.poster)video.poster=s.poster;
 if(window.Hls&&Hls.isSupported()){
   const hls=new Hls({enableWorker:true}); hls.loadSource(s.url); hls.attachMedia(video);
   hls.on(Hls.Events.MANIFEST_PARSED,(_,data)=>{video.play().catch(()=>{});
     if(data.levels.length>1){q.hidden=false;q.innerHTML='<option value="-1">Auto</option>'+data.levels.map((l,i)=>`<option value="${i}">${l.height||Math.round(l.bitrate/1000)+"k"}p</option>`).join("");q.onchange=()=>hls.currentLevel=+q.value;}});
   let retries=0; hls.on(Hls.Events.ERROR,(_,data)=>{if(!data.fatal)return;
     if(data.type===Hls.ErrorTypes.NETWORK_ERROR&&retries++<5)setTimeout(()=>hls.startLoad(),2000);
     else if(data.type===Hls.ErrorTypes.MEDIA_ERROR)hls.recoverMediaError();
     else fail("Stream load nahi hua, link check karo.");});
 }else if(video.canPlayType("application/vnd.apple.mpegurl")){video.src=s.url;video.play().catch(()=>{});}
 else fail("Is browser me HLS support nahi hai.");
}).catch(()=>fail("streams.json load nahi hua."));