import {statusFor, labels, terminalStates, duration, messageGroups} from './state.mjs';

const $ = id => document.getElementById(id);
// state 是当前窗口视图，不是持久任务数据，也不是新的 Agent 实例。
// wid/sid/path 指用户正在浏览的对象；后台执行对象要看 detail.live.session_id。
// detail 是服务端快照，projects/sessions 是导航；drafts 必须按完整值替换。
// connected/socket/retry 管传输，closed/closing 管退出；断线只会产生 unknown。
// sending 仅防本地连点；refreshAgain/refreshTask 合并刷新并拒绝跨视图迟到响应。
const state = {wid:null, sid:null, path:null, detail:null, sessions:[], projects:[], connected:false, closed:false, closing:false,
  archived:false, pendingRequests:new Set(), composerDrafts:new Map(), composerKey:null, refreshAgain:false, refreshTask:null, socket:null, retry:null, removeTarget:null, removing:false, projectsSeq:-1, defaultSessionPermission:'full_access', sessionIsolation:'worktree'};
const el = (tag, cls, text) => {const node=document.createElement(tag); if(cls)node.className=cls; if(text!==undefined)node.textContent=text; return node;};

// 输入草稿与HTTP占用也按会话保存，迟到的A请求不能清空或禁用B的输入。
const inputKey = () => `${state.wid}/${state.sid}`;
const isSending = () => state.pendingRequests.has(inputKey());
// 同源 HTTP 包装；这里的 Cookie 属于本机 UI，不接触模型 API Key。
async function api(path, options={}) {
  const response=await fetch(path,{...options,credentials:'same-origin',headers:{'Content-Type':'application/json','X-Kaki-Client':'1'},
    body:options.body===undefined?undefined:JSON.stringify(options.body)});
  if(!response.ok){let message; try{message=(await response.json()).error;}catch{message=await response.text().catch(()=>null);} throw new Error(message||`请求未完成 (${response.status})`);}
  return response.json();
}
function showError(error){$('error-banner').textContent=error?.message||String(error);$('error-banner').hidden=false;}
function clearError(){$('error-banner').hidden=true;}
// 路由使用当前浏览的 wid/sid；它们不等于后台正在执行的会话。
function route(suffix=''){return `/api/workspaces/${state.wid}/sessions/${state.sid}${suffix}`;}
function timeLabel(value){return value?new Date(value).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}):'';}

// 读取导航与模型显示信息，项目列表不表示所有 Engine 已初始化。
async function loadProjects(){
  const info=await api('/api/state');if(info.seq<state.projectsSeq)return info;state.projectsSeq=info.seq;state.projects=info.projects;state.defaultSessionPermission=info.default_session_permission_mode||'full_access';state.sessionIsolation=info.session_isolation||'shared';$('model').textContent=info.model.replace(/^openai\//,'');
  // 其他窗口也可能移除当前项目；清空视图，不能继续用失效的 wid/sid 发送请求。
  if(state.path&&!state.projects.some(project=>project.path===state.path)){
    state.wid=state.sid=state.path=state.detail=null;state.sessions=[];state.archived=false;state.composerKey=null;
    $('new-session-dialog').close();$('session-dialog').close();
    $('prompt').value='';$('project-title').textContent='Kaki';$('project-title').title='';$('session-title').textContent='新会话';
    clearError();renderSessions();renderTranscript();updateStatus();
  }
  renderProjects();return info;
}
function renderProjects(){
  $('projects').replaceChildren();
  for(const project of state.projects){
    const row=el('div','project-item');
    const button=el('button',`project-row${project.path===state.path?' selected':''}`);button.title=project.path;
    button.append(el('span','folder','▱'),el('span','',project.name));button.onclick=()=>openWorkspace(project.path).catch(showError);
    const remove=el('button','project-remove','×');remove.type='button';remove.ariaLabel=`删除工作区 ${project.name}`;
    remove.title=project.busy?'请先停止或等待任务结束':'从 App 删除工作区';
    remove.disabled=project.busy||!state.connected||state.closed||state.closing||state.removing;
    remove.onclick=()=>{state.removeTarget=project;$('remove-project-path').textContent=project.path;$('remove-project-error').textContent='';$('remove-project-dialog').showModal();$('remove-project-cancel').focus();};
    row.append(button,remove);$('projects').append(row);
  }
}
async function removeWorkspace(){
  if(!state.removeTarget||state.removing)return;
  const path=state.removeTarget.path;state.removing=true;
  $('remove-project-confirm').disabled=$('remove-project-cancel').disabled=true;
  $('remove-project-confirm').textContent='正在删除…';$('remove-project-error').textContent='';renderProjects();
  try{
    await api('/api/workspaces',{method:'DELETE',body:{path}});
    await loadProjects();$('remove-project-dialog').close();state.removeTarget=null;
  }catch(error){$('remove-project-error').textContent=error.message;}
  finally{state.removing=false;$('remove-project-confirm').disabled=$('remove-project-cancel').disabled=false;$('remove-project-confirm').textContent='删除工作区';renderProjects();}
}
// 等待请求时可能已经切项目，用 workspace 对比拒绝迟到结果覆盖新视图。
async function loadSessions(){
  if(!state.wid)return;
  const workspace=state.wid;const data=await api(`/api/workspaces/${workspace}/sessions?archived=${state.archived?1:0}`);
  if(workspace!==state.wid)return;
  state.sessions=data.sessions;renderSessions();
}
// 侧栏按持久会话状态显示；只有匹配 live.session_id 才标记该会话正在运行。
function renderSessions(){
  $('sessions').replaceChildren();
  for(const session of state.sessions){
    const live=state.detail?.live;const running=session.busy||live?.busy&&live.session_id===session.id;
    const button=el('button',`session-row${session.id===state.sid?' selected':''}`);button.title=session.title;
    button.append(el('i',`dot ${running?'running':session.status||''}`));
    const copy=el('div','session-copy');copy.append(el('div','session-name',session.title),el('div','session-preview',running?(labels[session.phase]||live?.label||'正在运行'):(session.preview||'开始新的对话')));
    button.append(copy);button.onclick=()=>selectSession(session.id).catch(showError);$('sessions').append(button);
  }
  if(!state.sessions.length)$('sessions').append(el('div','empty-history',state.archived?'没有归档会话':'还没有会话'));
  $('archive-toggle').textContent=state.archived?'返回会话':'查看归档';
}
// 通过后端创建/复用项目内核，再加载会话；打开项目本身不提交任务。
async function openWorkspace(path){
  clearError();const result=await api('/api/workspaces',{method:'POST',body:{path}});
  state.wid=result.workspace_id;state.path=result.path;state.archived=false;
  await loadProjects();if(state.wid!==result.workspace_id)return;await loadSessions();
  await selectSession(result.session_id||state.sessions[0]?.id);
  $('project-dialog').close();$('prompt').focus();
}
window.kakiOpenWorkspace = path => openWorkspace(path).catch(showError);
// 只切换浏览视图，后台执行中的 Runtime 会话不能因此被切走。
async function selectSession(identity){
  if(state.composerKey)state.composerDrafts.set(state.composerKey,$('prompt').value);
  state.sid=identity;state.detail=null;state.composerKey=inputKey();$('prompt').value=state.composerDrafts.get(state.composerKey)||'';clearError();renderSessions();
  if(identity)await refresh();else{renderTranscript();updateStatus();}
}
// 合并并发刷新请求；返回时再次校验 wid/sid，避免旧 HTTP 响应覆盖新选择。
async function refresh(){
  if(!state.wid||!state.sid||state.closed)return;
  state.refreshAgain=true;
  if(state.refreshTask)return state.refreshTask;
  state.refreshTask=(async()=>{
    while(state.refreshAgain&&!state.closed){
      state.refreshAgain=false;const workspace=state.wid, session=state.sid;
      let detail;
      try{detail=await api(route());}catch(error){if(workspace!==state.wid||session!==state.sid)continue;throw error;}
      if(workspace!==state.wid||session!==state.sid)continue;
      state.detail=detail;$('session-title').textContent=detail.session.title;
      $('project-title').textContent=state.path?.split('/').at(-1)||'工作区';$('project-title').title=state.path||'';
      renderTranscript();updateStatus();await loadSessions();
    }
  })().finally(()=>{state.refreshTask=null;});
  return state.refreshTask;
}
// 模型生成的链接只保留 HTTP(S)，新窗口禁 opener，不能变成本机脚本入口。
function safelyLink(container){
  for(const link of container.querySelectorAll('a')){
    try{const url=new URL(link.getAttribute('href'),location.origin); if(!['https:','http:'].includes(url.protocol)){link.removeAttribute('href');continue;}link.target='_blank';link.rel='noopener noreferrer';}catch{link.removeAttribute('href');}
  }
}
// 历史 HTML 来自服务端受限 Markdown；实时草稿仅用 textContent 展示。
function assistant(text, html=null){
  const outer=el('div','message assistant');const label=el('div','assistant-label');const icon=el('img');icon.src='/assets/icon.svg';icon.alt='';
  label.append(icon,el('span','','Kaki'));outer.append(label);
  const body=el('div',html===null?'live-draft':'');if(html===null)body.textContent=text;else{body.innerHTML=html;safelyLink(body);}outer.append(body);return outer;
}
// 按实际工具 state 显示成功/失败/拒绝/未知，退出0也不代表整项任务完成。
function toolCard(tool){
  const card=el('details','tool-card');const symbol=tool.state==='running'?'◌':tool.state==='succeeded'?'✓':'!';
  card.append(el('summary','',`${symbol} ${tool.name} · ${{running:'执行中',succeeded:'成功',unknown:'结果未知',planned:'已排队',failed:'失败',cancelled:'已停止',denied:'已拒绝，未执行'}[tool.state]||'未成功'}`));
  card.append(el('pre','',JSON.stringify(tool.arguments||{},null,2)+(tool.preview?'\n\n'+tool.preview:'')));return card;
}
// 历史记录按 Turn 分组重绘；保留滚动意图，工具与 live 使用 call_id 去重。
function renderTranscript(){
  const scroll=$('transcript');const keepBottom=scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<120;
  $('messages').replaceChildren();const groups=messageGroups(state.detail);
  $('welcome').hidden=groups.length>0; $('welcome-open').hidden=!!state.wid;
  for(const turn of groups){
    const section=el('section','turn');section.dataset.turnId=turn.id;
    for(const message of turn.messages){section.append(message.role==='user'?el('div','message user',message.text):assistant(message.text,message.html));}
    for(const tool of turn.tools||[])section.append(toolCard(tool));
    if(terminalStates.has(turn.status)){
      if(turn.status==='failed')section.append(el('div','turn-error',turn.error||turn.result?.text||'任务失败，未标记成功'));
      else if(['cancelled','interrupted'].includes(turn.status)&&!turn.messages.some(m=>m.role==='assistant'))section.append(el('div','muted',turn.result?.text||labels[turn.status]));
      const footer=el('div','turn-footer');footer.append(el('span',`end-badge ${turn.status}`,({completed:'✓ 已完成',failed:'! 失败',cancelled:'■ 已停止',interrupted:'! 未完成'})[turn.status]));
      if(turn.result?.usage)footer.append(el('span','',`${turn.result.usage.total_tokens||0} tokens · ${turn.result.usage.calls||0} 次模型调用`));
      if(turn.result?.verification?.commands?.length)footer.append(el('span','',`测试记录：${turn.result.verification.status}`));
      const stamp=el('time','',timeLabel(turn.ended));stamp.dateTime=turn.ended||'';footer.append(stamp);section.append(footer);
    }
    $('messages').append(section);
  }
  renderLive();if(keepBottom)scroll.scrollTop=scroll.scrollHeight;
}
// 草稿值是完整投影，不是新增 token 片段；与已持久化消息分开容器显示。
function renderLive(){
  const scroll=$('transcript'), keepBottom=scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<160;
  const container=$('live-message');container.replaceChildren();const detail=state.detail, live=detail?.live;
  if(!detail||live?.session_id!==state.sid)return;
  if(live.pending_text)container.append(el('div','message user',live.pending_text));
  for(const text of Object.values(live.drafts||{}))container.append(assistant(text));
  if(live.busy){
    const recorded=new Set((detail.turns.find(t=>t.id===live.turn_id)?.tools||[]).map(t=>t.tool_call_id));
    for(const tool of live.tools||[])if(tool.state==='running'&&!recorded.has(tool.tool_call_id))container.append(toolCard(tool));
    const box=el('div','working-card');box.append(el('i','spin'),document.createTextNode(labels[live.phase]||'正在运行'));
    container.append(box);
  }else if(live.result?.status==='failed'&&!detail.turns.some(t=>t.id===live.turn_id))container.append(el('div','turn-error',live.result.error||live.result.text));
  if(keepBottom)scroll.scrollTop=scroll.scrollHeight;
}
// 所有按钮能力来自 statusFor；断线、准备、收尾和待回答都不是 idle。
function updateStatus(){
  const status=statusFor(state.detail,state.connected,state.closed,state.closing);
  $('status-strip').className=`status-strip ${status.phase}`;$('status-text').textContent=status.label;
  $('status-symbol').className=status.busy?'spin':'status-symbol';
  $('status-symbol').textContent=status.busy?'':status.phase==='completed'?'✓':status.phase==='failed'?'!':status.phase==='cancelled'?'■':'○';
  $('send').disabled=!status.canSend||isSending();$('prompt').disabled=!state.wid||state.closed||!!state.detail?.session.archived;
  $('send').textContent=status.question?'↵':'↑';$('send').ariaLabel=status.question?'回答问题':'发送任务';
  $('stop-task').hidden=!status.canStop;$('stop-task').disabled=isSending();
  $('session-menu').disabled=!state.sid;$('new-chat').disabled=!state.wid||!state.connected||state.closed;
  $('permission-mode').hidden=!state.detail;
  $('permission-mode').textContent=state.detail?.session.permission_mode==='full_access'?'完全授权':'按需确认';
  const execution=state.detail?.execution;
  $('execution-location').hidden=!execution?.path;
  $('execution-location').textContent=execution?.path?(execution.status==='ready'?`会话执行目录：${execution.path} · 初始分支：${execution.branch} · 修改保留在本会话工作树`:`会话目录准备${execution.status==='failed'?'失败，目录记录已保留':'中'}：${execution.path}`):'';
  $('jump-running').hidden=!status.otherRunning;
  $('composer-hint').textContent=status.question?'回答当前问题 · Enter 发送':status.otherRunning?'同一仓库的另一会话正在运行':status.busy?'任务仍在执行；需要结束时点“停止本轮”':'Enter 发送 · Shift+Enter 换行';
  $('connection').className=state.connected&&!state.closed?'':'offline';
  $('connection').replaceChildren(el('i','dot'),document.createTextNode(state.closing?'正在退出':state.closed?'已退出':state.connected?'本机已连接':'正在重连'));
  const own=state.detail?.live?.session_id===state.sid;
  const warnings=own?(state.detail.live.warnings||[]):[];
  $('warning-banner').hidden=!warnings.length;$('warning-banner').textContent=warnings.length?'提示：'+[...new Set(warnings)].join('；'):'';
  const question=own?status.question:null;$('question').hidden=!question;
  if(question){$('question-text').textContent=({approval:'【操作授权】',clarification:'【任务澄清】',task:'【补充信息】'}[question.kind]||'')+question.question;$('question-options').replaceChildren();for(const option of question.options){const button=el('button','',option);button.onclick=()=>sendText(option).catch(showError);$('question-options').append(button);}}
  updateElapsed();
}
// 计时只做展示，不能据运行时长推断卡死、成功或可否再发任务。
function updateElapsed(){
  const live=state.detail?.live;
  $('elapsed').textContent=live?.busy&&live.session_id===state.sid&&live.started_at?`已运行 ${duration(Date.now()/1000-live.started_at)}`:'';
}
// 待确认时发送 answer，否则生成幂等 request_id 接单；真正授权仍由后端校验。
async function sendText(text){
  const status=statusFor(state.detail,state.connected,state.closed,state.closing);if(!status.canSend||!text.trim()||isSending())return;
  const key=inputKey(), draft=$('prompt').value;state.pendingRequests.add(key);clearError();updateStatus();
  try{
    if(status.question)await api(route('/answer'),{method:'POST',body:{question_id:status.question.id,text}});
    else await api(route('/send'),{method:'POST',body:{text,request_id:crypto.randomUUID()}});
    if(inputKey()===key&&$('prompt').value===draft)$('prompt').value='';
    if(state.composerDrafts.get(key)===draft)state.composerDrafts.delete(key);
    if(inputKey()===key)await refresh();
  }finally{state.pendingRequests.delete(key);updateStatus();}
}
// 停止当前 Turn 后等待服务器收尾；本机 App 进程保持运行。
async function stopTask(){
  if(isSending())return;const key=inputKey();state.pendingRequests.add(key);updateStatus();
  try{await api(route('/stop'),{method:'POST',body:{}});if(inputKey()===key)await refresh();}finally{state.pendingRequests.delete(key);updateStatus();}
}
// 新建导航会话，不直接创建新模型循环；真正发任务时才切执行会话。
async function newSession(){
  if(!state.wid){$('project-dialog').showModal();return;}
  $('new-session-name').value='新会话';$('new-session-permission').value=state.defaultSessionPermission;
  $('new-session-error').textContent='';$('new-session-dialog').showModal();$('new-session-name').focus();
}
async function createSession(){
  const workspace=state.wid;if(!workspace)return;
  $('new-session-create').disabled=true;
  try{
    const result=await api(`/api/workspaces/${workspace}/sessions`,{method:'POST',body:{title:$('new-session-name').value,permission_mode:$('new-session-permission').value}});
    $('new-session-dialog').close();if(workspace!==state.wid)return;
    state.archived=false;await loadSessions();await selectSession(result.session_id);$('prompt').focus();
  }catch(error){$('new-session-error').textContent=error.message;}
  finally{$('new-session-create').disabled=false;}
}
// 退出要请求后台 shutdown，仅关闭浏览器标签不会执行这个资源清理流程。
async function quitApp(){
  if(state.closed)return;await api('/api/shutdown',{method:'POST',body:{}});
  state.closed=true;state.closing=true;updateStatus();
}
// WebSocket 是进度投影；重连后查询事实，断线不能伪装成任务已完成。
function connect(){
  if(state.closed)return;
  const socket=new WebSocket(location.origin.replace('http:','ws:')+'/api/events');state.socket=socket;
  // reload/resync 都重读权威事实；增量通知没有赋予前端决定执行终态的权限。
  socket.onmessage=event=>{
    const data=JSON.parse(event.data);
    if(data.type==='connected'){state.connected=true;clearError();updateStatus();loadProjects().then(loadSessions).then(refresh).catch(showError);return;}
    if(data.type==='app.closing'||data.type==='app.closed'){state.closed=true;state.closing=true;updateStatus();renderProjects();return;}
    if(data.type==='projects.changed'){loadProjects().then(loadSessions).then(refresh).catch(showError);return;}
    if(data.type==='resync'){loadProjects().then(loadSessions).then(refresh).catch(showError);return;}
    if(data.type==='navigate'){
      const project=state.projects.find(p=>p.workspace_id===data.workspace_id);
      if(project)openWorkspace(project.path).then(()=>selectSession(data.session_id)).catch(showError);
      else loadProjects().then(()=>{const p=state.projects.find(p=>p.workspace_id===data.workspace_id);if(p)return openWorkspace(p.path);}).catch(showError);
      return;
    }
    if(data.type==='workspace.changed'&&data.workspace_id===state.wid&&(state.sessionIsolation==='shared'||data.live?.session_id===state.sid)){
      if(state.detail)state.detail.live=data.live;
      renderLive();updateStatus();renderSessions();if(data.reload)refresh().catch(showError);
    }
    if(data.type==='workspace.changed'){
      const project=state.projects.find(p=>p.workspace_id===data.workspace_id);
      if(project){project.busy=data.project_busy??!!data.live?.busy;renderProjects();}
      if(data.workspace_id===state.wid){
        const session=state.sessions.find(s=>s.id===data.live?.session_id);
        if(session){session.busy=!!data.live.busy;session.phase=data.live.phase;renderSessions();}
        if(data.reload&&data.live?.session_id!==state.sid)loadSessions().catch(showError);
      }
    }
  };
  // 网络中断只重连，不重发用户任务或已执行工具；幂等和恢复由内核负责。
  socket.onclose=()=>{state.connected=false;if(state.closed)state.closing=false;updateStatus();renderProjects();if(!state.closed)state.retry=setTimeout(connect,1500);};
  socket.onerror=()=>socket.close();
}

$('open-project').onclick=$('welcome-open').onclick=()=>{$('project-error').textContent='';$('project-dialog').showModal();$('project-path').focus();};
$('project-cancel').onclick=()=>$('project-dialog').close();
$('remove-project-cancel').onclick=()=>$('remove-project-dialog').close();
$('remove-project-dialog').oncancel=event=>{if(state.removing)event.preventDefault();};
$('remove-project-form').onsubmit=event=>{event.preventDefault();removeWorkspace().catch(showError);};
$('project-form').onsubmit=async event=>{event.preventDefault();try{await openWorkspace($('project-path').value);}catch(error){$('project-error').textContent=error.message;}};
$('new-chat').onclick=()=>newSession().catch(showError);
$('new-session-cancel').onclick=()=>$('new-session-dialog').close();
$('new-session-form').onsubmit=event=>{event.preventDefault();createSession().catch(showError);};
$('composer').onsubmit=event=>{event.preventDefault();sendText($('prompt').value).catch(showError);};
$('stop-task').onclick=()=>stopTask().catch(showError);
$('quit-app').onclick=()=>quitApp().catch(showError);
$('prompt').onkeydown=event=>{if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){event.preventDefault();sendText(event.target.value).catch(showError);}};
$('jump-running').onclick=()=>selectSession(state.detail.live.session_id).catch(showError);
$('archive-toggle').onclick=async()=>{state.archived=!state.archived;await loadSessions();};
$('session-menu').onclick=()=>{if(!state.detail)return;$('rename-title').value=state.detail.session.title;$('session-permission').value=state.detail.session.permission_mode||'ask';$('save-session-permission').disabled=!!state.detail.live?.busy&&state.detail.live.session_id===state.sid;$('session-error').textContent='';$('archive-session').textContent=state.detail.session.archived?'恢复会话':'归档会话';$('session-dialog').showModal();};
$('save-session-permission').onclick=async()=>{try{await api(route(),{method:'PATCH',body:{permission_mode:$('session-permission').value}});$('session-dialog').close();await refresh();}catch(error){$('session-error').textContent=error.message;}};
$('session-cancel').onclick=()=>$('session-dialog').close();
$('rename-form').onsubmit=async event=>{event.preventDefault();try{await api(route(),{method:'PATCH',body:{title:$('rename-title').value}});$('session-dialog').close();await refresh();}catch(error){showError(error);}};
$('archive-session').onclick=async()=>{try{await api(route(),{method:'PATCH',body:{archived:!state.detail.session.archived}});$('session-dialog').close();await loadSessions();await refresh();}catch(error){showError(error);}};
for(const button of document.querySelectorAll('[data-prompt]'))button.onclick=()=>{$('prompt').value=button.dataset.prompt;$('prompt').focus();};
document.addEventListener('keydown',event=>{
  if((event.metaKey||event.ctrlKey)&&event.key.toLowerCase()==='n'){event.preventDefault();newSession().catch(showError);}
  if(event.ctrlKey&&!event.metaKey&&event.key.toLowerCase()==='c'){event.preventDefault();quitApp().catch(showError);}
});
setInterval(updateElapsed,1000);
// 启动顺序：导航 → 事件连接 → 首次历史刷新；拿不到有效本机 capability 时由启动器重新连接。
try{
  const info=await loadProjects();connect();if(info.initial_error)showError(info.initial_error);
  if(info.initial){const project=state.projects.find(p=>p.workspace_id===info.initial.workspace_id);if(project){state.wid=info.initial.workspace_id;state.path=project.path;await loadSessions();await selectSession(info.initial.session_id);renderProjects();}}
  updateStatus();
}catch(error){showError(error);$('status-text').textContent='请从 Kaki App 启动器重新打开窗口';}
