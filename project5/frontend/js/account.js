const nav = document.querySelector('#account-nav');
try {
 const response = await fetch('/api/auth/me');
 if (!response.ok) throw new Error('账号状态加载失败');
 const user = await response.json();
 if (user) {
  nav.replaceChildren();
  const name = document.createElement('span'); name.textContent = user.username; nav.append(name);
  const favorites=document.createElement('a'); favorites.href='/favorites'; favorites.className='button'; favorites.textContent='我的收藏'; nav.append(favorites);
  if (user.is_admin) { const a = document.createElement('a'); a.href='/admin'; a.className='button'; a.textContent='数据治理后台 ↗'; nav.append(a); }
  const out = document.createElement('button'); out.textContent='退出登录';
  out.onclick=async()=>{const r=await fetch('/api/auth/logout',{method:'POST'}); if(r.ok) location.href='/login';}; nav.append(out);
 }
} catch { nav.textContent='账号状态加载失败，请刷新页面'; }
