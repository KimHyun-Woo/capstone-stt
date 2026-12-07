export function enableReorder(container,isFolder,storeOrder) {
  const items=()=>Array.from(container.children);
  function place(source,target,side) {
    if (!source || !target || source===target) return;
    const order=items().map(item=>item.dataset.id);
    const id=source.dataset.id, original=order.indexOf(id);
    order.splice(original,1);
    const position=order.indexOf(target.dataset.id)+(side==="after"?1:0);
    if (position===original) return;
    order.splice(position,0,id);
    storeOrder(order,id,position);
  }
  container.addEventListener("keydown",event=>{
    if (container.classList.contains("sorting") || !event.target.matches(".grip") || !["ArrowUp","ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    const source=event.target.closest("[data-id]"), order=items();
    const forward=event.key==="ArrowDown";
    place(source,order[order.indexOf(source)+(forward?1:-1)],forward?"after":"before");
  });
  enableRowDrag(container,place,isFolder);
}
function enableRowDrag(container,place,isFolder) {
  let suppressClick=false;
  container.addEventListener("click",event=>{
    if (suppressClick && event.detail) {
      event.preventDefault();
      event.stopPropagation();
    }
  },true);
  container.addEventListener("pointerdown",start=>{
    if (!start.isPrimary || start.button!==0) return;
    suppressClick=false;
    const source=start.target.closest("[data-id]");
    if (!source || start.target.closest("input") || container.children.length<2) return;
    if (isFolder && !start.target.closest(".grip")) return;

    const rows=Array.from(container.children), from=rows.indexOf(source);
    const scrollHost=isFolder?container:document.scrollingElement;
    const initialScroll=scrollHost.scrollTop;
    const listeners=new AbortController(), options={signal:listeners.signal};
    let bounds, clientY=start.clientY, to=from, frame=0;

    function preview() {
      const origin=bounds[from];
      const travel=clientY-start.clientY+scrollHost.scrollTop-initialScroll;
      const delta=Math.max(bounds[0].top-origin.top,Math.min(travel,bounds.at(-1).bottom-origin.bottom));
      source.style.transform="translateY("+delta+"px)";
      // Compare the leading edge with the original midpoints, even as the other rows slide.
      let slot=from;
      if (delta<0) {
        while (slot>0 && origin.top+delta < bounds[slot-1].top+bounds[slot-1].height/2) slot--;
      } else {
        while (slot<rows.length-1 && origin.bottom+delta > bounds[slot+1].top+bounds[slot+1].height/2) slot++;
      }
      if (slot===to) return;
      to=slot;
      rows.forEach((row,index)=>{
        if (index===from) return;
        let offset=0;
        if (index>=to && index<from) offset=origin.height;
        if (index>from && index<=to) offset=-origin.height;
        row.style.transform="translateY("+offset+"px)";
      });
    }
    function track() {
      if (!source.isConnected || !source.getClientRects().length) { finish(false); return; }
      const view=isFolder?container.getBoundingClientRect():{top:0,bottom:innerHeight};
      const edge=Math.min(36,(view.bottom-view.top)/4);
      if (clientY<view.top+edge) scrollHost.scrollBy(0,-10);
      else if (clientY>view.bottom-edge) scrollHost.scrollBy(0,10);
      preview();
      frame=requestAnimationFrame(track);
    }
    function finish(commit) {
      listeners.abort();
      if (!bounds) return;
      cancelAnimationFrame(frame);
      if (container.hasPointerCapture(start.pointerId)) container.releasePointerCapture(start.pointerId);
      const animate=source.isConnected && !matchMedia("(prefers-reduced-motion: reduce)").matches;
      const lastTops=animate?new Map(rows.map(row=>[row.dataset.id,row.getBoundingClientRect().top])):null;
      container.classList.remove("sorting"); source.classList.remove("lifted");
      rows.forEach(row=>row.style.removeProperty("transform"));
      if (commit && source.isConnected) place(source,rows[to],to>from?"after":"before");
      if (animate) for (const row of container.children) {
        const offset=lastTops.get(row.dataset.id)-row.getBoundingClientRect().top;
        if (Math.abs(offset)>1) row.animate([{transform:"translateY("+offset+"px)"},{transform:"none"}],{duration:150,easing:"ease-out"});
      }
    }
    window.addEventListener("pointermove",event=>{
      if (event.pointerId!==start.pointerId) return;
      clientY=event.clientY;
      if (bounds || Math.abs(clientY-start.clientY)<5) return;
      if (!source.isConnected || !event.buttons) { finish(false); return; }
      rows.forEach(row=>row.getAnimations().forEach(animation=>animation.cancel()));
      bounds=rows.map(row=>row.getBoundingClientRect());
      suppressClick=true;
      container.setPointerCapture(start.pointerId);
      container.classList.add("sorting"); source.classList.add("lifted");
      track();
    },options);
    window.addEventListener("pointerup",event=>{
      if (event.pointerId!==start.pointerId) return;
      clientY=event.clientY;
      if (bounds) preview();
      const box=container.getBoundingClientRect();
      finish(event.clientX>=box.left && event.clientX<=box.right && clientY>=box.top && clientY<=box.bottom);
    },options);
    const cancel=()=>finish(false);
    window.addEventListener("pointercancel",event=>{ if (event.pointerId===start.pointerId) cancel(); },options);
    container.addEventListener("lostpointercapture",event=>{ if (event.target===container) cancel(); },options);
    window.addEventListener("blur",cancel,options);
    window.addEventListener("resize",cancel,options);
    window.addEventListener("keydown",event=>{ if (event.key==="Escape") cancel(); },options);
  });
}
