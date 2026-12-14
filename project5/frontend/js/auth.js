const register = location.pathname === '/register';
const form = document.querySelector('form'), message=document.querySelector('#message'), submit=document.querySelector('#submit');
document.title = `JobLens · ${register?'注册':'登录'}`;
if (register) { document.querySelector('#heading').textContent='创建你的账号'; document.querySelector('#intro').textContent='注册后即可使用普通用户账号登录。'; submit.textContent='注册'; document.querySelector('#confirm-label').hidden=false; form.elements.confirm.required=true; form.elements.password.autocomplete='new-password'; }
document.querySelector('#switch').innerHTML=register?'已有账号？ <a href="/login">去登录</a>':'还没有账号？ <a href="/register">创建账号</a>';
form.onsubmit=async(event)=>{
 event.preventDefault(); message.textContent='';
 if(register && form.elements.password.value!==form.elements.confirm.value){message.textContent='两次输入的密码不一致';return;}
 submit.disabled=true;
 try {
 const response=await fetch('/api/auth/'+(register?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:form.elements.username.value,password:form.elements.password.value})});
 const data=await response.json();
 if(!response.ok) throw new Error(typeof data.detail==='string'?data.detail:'请检查用户名和密码格式');
 if(register){form.reset(); message.textContent='注册成功，请前往登录。'; document.querySelector('#switch a').focus();}
 else location.href=data.is_admin?'/admin':'/';
 } catch(error){message.textContent=error.message;} finally{submit.disabled=false;}
};
