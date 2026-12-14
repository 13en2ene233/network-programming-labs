export const $ = id => document.getElementById(id);
export const esc = value => String(value ?? '暂无').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const number = n => n == null ? '暂无' : Number(n).toLocaleString('zh-CN',{maximumFractionDigits:2});
export async function api(path,options={}){
  const response=await fetch(path,options);
  const body=await response.json();
  if(!response.ok) throw new Error(typeof body.detail==='string'?body.detail:JSON.stringify(body.detail));
  return body;
}
export function error(e){$('error').textContent=e.message; $('error').classList.remove('hidden');}
export function clearError(){$('error').classList.add('hidden');}
export function showJSON(title,value){$('dialog-title').textContent=title;$('dialog-body').textContent=JSON.stringify(value,null,2);$('dialog').showModal();}
export function table(headers,rows){return `<div class="table-wrap"><table><thead><tr>${headers.map(x=>`<th>${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.length?rows.map(row=>`<tr>${row.map(cell=>`<td>${cell}</td>`).join('')}</tr>`).join(''):`<tr><td colspan="${headers.length}">暂无记录</td></tr>`}</tbody></table></div>`;}

