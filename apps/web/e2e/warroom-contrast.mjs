import assert from 'node:assert/strict';

// Test actual rendered command controls, not just color constants. Include
// navigation and the visual-only current mode because they share primary roles.
export async function auditPrimaryContrast(page) {
  const selectors='.button.primary, .personal-compose button[type=submit], .ceo-display-toolbar button[aria-pressed=true], .warroom-nav-button.active, .ds-main';
  const controls=await page.locator(selectors).evaluateAll(nodes=>nodes.filter(e=>!e.disabled&&e.getAttribute('aria-disabled')!=='true'&&e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0).map(e=>{
    const c=getComputedStyle(e);
    return {label:e.innerText||e.getAttribute('aria-label')||e.className,fg:c.color,bg:c.backgroundColor};
  }));
  function channels(value){
    const rgb=/^rgba?\((\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?)(?:,\s*(\d+(?:\.\d+)?))?\)$/.exec(value);
    if(rgb&&(!rgb[4]||Number(rgb[4])===1))return rgb.slice(1,4).map(x=>Number(x)/255);
    const srgb=/^color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\)$/.exec(value);
    if(srgb)return srgb.slice(1,4).map(Number);
    throw Error('Opaque primary surface required: '+value);
  }
  const luminance=values=>values.map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4).reduce((n,x,i)=>n+x*[.2126,.7152,.0722][i],0);
  for(const row of controls){
    const l=[luminance(channels(row.fg)),luminance(channels(row.bg))].sort((a,b)=>b-a);
    assert.ok((l[0]+.05)/(l[1]+.05)>=4.5,JSON.stringify(row));
  }
  assert.ok(controls.length,'No visible enabled primary control audited');
  return controls.length;
}
