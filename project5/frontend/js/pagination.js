export function pageTarget(page,pages,action){
 const target={first:1,back10:page-10,previous:page-1,next:page+1,forward10:page+10,last:pages}[action];
 return Math.max(1,Math.min(Math.max(1,pages),target??page));
}
export function createPager(previous,next,onChange){
 const buttons={previous,next};
 function add(action,label,anchor,before){
  const button=document.createElement('button');button.type='button';button.textContent=label;button.dataset.pageAction=action;
  anchor.insertAdjacentElement(before?'beforebegin':'afterend',button);buttons[action]=button;return button;
 }
 add('first','首页',previous,true);add('back10','前 10 页',previous,true);
 const forward=add('forward10','后 10 页',next,false);add('last','末页',forward,false);
 let state={page:1,pages:1,busy:true};
 for(const [action,button] of Object.entries(buttons))button.onclick=()=>{
  const target=pageTarget(state.page,state.pages,action);
  if(!state.busy&&target!==state.page)onChange(target);
 };
 function update(page,total,busy=false){
  state={page,pages:Math.max(1,Math.ceil(total/20)),busy};
  for(const [action,button] of Object.entries(buttons))button.disabled=busy||pageTarget(page,state.pages,action)===page;
 }
 update(1,0,true);return {update};
}
