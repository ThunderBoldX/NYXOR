'use strict';
const {app,BrowserWindow,session,ipcMain,protocol,net,Menu,Tray,nativeImage,shell,clipboard,powerSaveBlocker,screen}=require('electron');
const path=require('node:path'),fs=require('node:fs'),{pathToFileURL}=require('node:url');
const os=require('node:os');
const {Engine,validate,twitchURL}=require('./bridge.cjs');
const {TwitchLogin}=require('./twitch-login.cjs');
const {createRenewal}=require('./session-renewal.cjs');
const {Accounts}=require('./accounts.cjs');
const updater=require('./updater.cjs').createUpdater({app,net,shell});
const {displayBounds,shouldStartFarming}=require('./window-options.cjs');
const {readPlan,clearPlan,savePlan,writePlan,engineRoot,launchBackground,syncStartShortcut,accountLabel}=require('./background.cjs');
const smokeArg=process.argv.find(arg=>arg.startsWith('--smoke-dir='));
const smokeDir=smokeArg?path.resolve(smokeArg.slice('--smoke-dir='.length)):null;
if(smokeDir){fs.mkdirSync(smokeDir,{recursive:true});app.setPath('userData',path.join(smokeDir,'user-data'));}
protocol.registerSchemesAsPrivileged([{scheme:'nyxor',privileges:{standard:true,secure:true,supportFetchAPI:true}}]);
let window,tray,engine,login,accounts,deviceLink,quitting=false,powerId,refreshTimer,lastSnapshot,lastTrayKey,lastSnapshotAt=0,bootGeneration=0;
let backgroundPlan;
const ui=path.join(__dirname,'generated/ui');
const workerExe=path.join(process.resourcesPath,'engine/NYXOR.exe');
function show(){if(!window.isVisible())window.maximize();if(window.isMinimized())window.restore();window.show();window.focus();}
function syncStatus(data){
 if(!data?.settings)return;
 lastSnapshot=data;lastSnapshotAt=Date.now();
 const low=data.settings.low_resource===true;
 if(window&&window.resourceMode!==low){
  window.webContents.setImageAnimationPolicy(low?'noAnimation':'animate');
  window.resourceMode=low;
 }
 for(const slot of accounts?.slots.values()||[])if(slot.priorityLow!==low&&slot.engine.child?.pid){
  try{os.setPriority(slot.engine.child.pid,low?os.constants.priority.PRIORITY_BELOW_NORMAL:os.constants.priority.PRIORITY_NORMAL);slot.priorityLow=low;}catch{}
 }
 const prevent=data.accounts?data.accounts.some(row=>row.running&&!accounts.get(row.id).data?.settings.energy_saver):data.running&&!data.settings.energy_saver;
 if(prevent&&powerId===undefined)powerId=powerSaveBlocker.start('prevent-app-suspension');
 if(!prevent&&powerId!==undefined){powerSaveBlocker.stop(powerId);powerId=undefined;}
 if(!tray)return;
 const uk=data.settings.language==='uk';
 const game=data.state?.game,channel=data.state?.channel;
 const detail=[game,channel].filter(value=>value&&value!=='—').join(' · ');
 const others=(data.accounts||[]).filter(row=>row.running).map(row=>'@'+(row.account||row.id.slice(0,8))+': '+[row.game,row.channel].filter(v=>v&&v!=='—').join(' · '));
 const trayKey=JSON.stringify([uk,data.running,detail,others]);
 if(lastTrayKey===trayKey)return;
 lastTrayKey=trayKey;
 tray.setToolTip((others.length?('NYXOR · '+others.join(' | ')):('NYXOR · '+(data.running?(uk?'Працює':'Running'):(uk?'На паузі':'Paused'))+(detail?'\n'+detail:''))).slice(0,127));
 tray.setContextMenu(Menu.buildFromTemplate([
  {label:uk?'Відкрити NYXOR':'Open NYXOR',click:show},
  {label:data.running?(uk?'Зупинити фарм':'Stop farming'):(uk?'Запустити фарм':'Start farming'),click:async()=>{
   const result=await request({action:data.running?'stop':'start'}).catch(error=>({ok:false,error:error.message}));
   if(result.ok)syncStatus(result.data);else{show();await window.webContents.executeJavaScript(`toast(${JSON.stringify(result.error)})`).catch(()=>{});}
  }},
  {type:'separator'},
  {label:uk?'Вийти з NYXOR':'Quit NYXOR',click:()=>app.quit()}
 ]));
}
function startup(enabled){
 if(!app.isPackaged&&enabled)throw new Error('Autostart is available after installing NYXOR');
 if(app.isPackaged&&!smokeDir){
  app.setLoginItemSettings({openAtLogin:enabled,path:process.execPath,args:['--autostart']});
  if(app.getLoginItemSettings({path:process.execPath,args:['--autostart']}).openAtLogin!==enabled)throw new Error('Windows could not update autostart. Please retry.');
 }
}
async function request(data){
 const result=await accounts.route(data,requestFor);
 const active=accounts.index.active?accounts.get():null;engine=active?.engine;login=active?.login;
 if(result.ok&&result.data?.settings){
  if(backgroundPlan&&['start','stop','restart','logout','account_delete'].includes(data.action)){
   const id=data.account_id||result.data.active_account_id;
   const profiles=new Set(backgroundPlan.profiles);
   if(['start','restart'].includes(data.action)&&id)profiles.add(id);
   else for(const removed of data.ids||[id])profiles.delete(removed);
   backgroundPlan=writePlan(app.getPath('userData'),{...backgroundPlan,profiles:[...profiles]});
  }
  result.data.settings.background_mode=Boolean(backgroundPlan);
  syncStatus(result.data);
 }
 return result;
}
async function requestFor(slot,data){
 const {engine,login}=slot;
 if(data.action==='stop')login.cancelRenewal();
 if(data.action==='auth'){
  await login.start(true);return engine.request({action:'snapshot'});
 }
 if(data.action==='cancel_auth'){
  await login.close();return engine.request({action:'browser_cancel'});
 }
 if(data.action==='logout'){
  // Clear backend credentials even if Windows delays deleting Chrome's cache.
  await login.close();const result=await engine.request(data);
  if(result.ok){
   try{await login.logout();}catch{throw new Error(lastSnapshot?.settings?.language==='uk'?'Акаунт відключено, але Windows ще утримує профіль Twitch. Закрий вікно Twitch і спробуй підключитися знову.':'Account disconnected, but Windows still holds the Twitch profile. Close its window and try connecting again.');}
  }
  return result;
 }
 if(['start','restart'].includes(data.action)){
  const state=await engine.request({action:'snapshot'});
  if(state.data?.auth_mode==='browser'){
   try{await login.ensure();}catch(cause){throw Object.assign(new Error(state.data.settings.language==='uk'?'Не вдалося відновити вхід Twitch. Підключи Twitch заново у налаштуваннях.':'Could not restore Twitch login. Connect Twitch again in Settings.'),{code:cause.code});}
  }
 }
 if(data.action==='stop')await login.close();
 if(data.action==='open'){await shell.openExternal(twitchURL(data.url));return {ok:true,data:{}};}
 if(data.action==='copy_code'){
  const status=await engine.request({action:'snapshot'}),auth=status.data?.auth;
  if(!status.ok||auth?.status!=='pending'||auth.expires_at*1000<=Date.now())throw new Error('Request a new Twitch code first');
  clipboard.writeText(String(auth.code));return {ok:true,data:{}};
 }
 if(data.action==='background_settings'||data.action==='notification_settings'){
  await shell.openExternal(data.action==='background_settings'?'ms-settings:powersleep':'ms-settings:notifications');return {ok:true,data:{}};
 }
 const prior=lastSnapshot?.settings?.launch_on_boot===true;
 const boot=data.action==='settings'&&typeof data.values?.launch_on_boot==='boolean';
 if(boot)startup(data.values.launch_on_boot);
 let result;
 try{
  if(data.action==='restart'){result=await engine.request({action:'stop'});if(result.ok)result=await engine.request({action:'start'});}
  else result=await engine.request(data);
 }catch(error){if(boot)startup(prior);throw error;}
 if(boot&&!result.ok)startup(prior);
 return result;
}
async function smoke(){
 const errors=[];
 window.webContents.on('console-message',(_event,details)=>{if(details.level==='error')errors.push(details.message);});
 try{
  show();
  await new Promise(resolve=>setTimeout(resolve,300));
  await window.webContents.executeJavaScript('refresh(true)');
  const deadline=Date.now()+30000;
  while(Date.now()<deadline&&!await window.webContents.executeJavaScript('Boolean(model)'))await new Promise(resolve=>setTimeout(resolve,200));
  if(!await window.webContents.executeJavaScript('Boolean(model)'))throw new Error('UI did not receive engine state');
  const nativeArea=screen.getDisplayMatching(window.getBounds()).workArea,content=window.getContentBounds();
  if(content.width>nativeArea.width||content.height>nativeArea.height||content.x<nativeArea.x||content.y<nativeArea.y||content.x+content.width>nativeArea.x+nativeArea.width||content.y+content.height>nativeArea.y+nativeArea.height)throw new Error('Window content exceeds the display work area: '+JSON.stringify({nativeArea,content,bounds:window.getBounds()}));
  const status=await request({action:'snapshot'});
  if(!status.ok||status.data.platform!=='desktop'||status.data.authenticated)throw new Error('Unexpected first launch state');
  syncStatus({...status.data,accounts:undefined,running:true,settings:{...status.data.settings,energy_saver:false}});
  if(powerId===undefined||!powerSaveBlocker.isStarted(powerId))throw new Error('Normal mode did not prevent sleep');
  syncStatus({...status.data,accounts:undefined,running:true,settings:{...status.data.settings,energy_saver:true}});
  if(powerId!==undefined)throw new Error('Energy saver did not release the power blocker');
  syncStatus(status.data);
  if(tray.isDestroyed())throw new Error('Tray was not created');
  const queue=await request({action:'queue',items:['Rust']});if(!queue.ok||queue.data.queue[0]!=='Rust')throw new Error('Queue persistence failed');
  const power=await request({action:'settings',values:{energy_saver:true,language:'en'}});if(!power.ok||!power.data.settings.energy_saver)throw new Error('Settings failed');
  const minimal=await request({action:'settings',values:{low_resource:true}});
  if(!minimal.data.settings.low_resource||os.getPriority(engine.child.pid)!==os.constants.priority.PRIORITY_BELOW_NORMAL)throw new Error('Resource mode did not lower engine priority: '+os.getPriority(engine.child.pid));
  await request({action:'settings',values:{low_resource:false}});
  if(os.getPriority(engine.child.pid)!==os.constants.priority.PRIORITY_NORMAL)throw new Error('Resource mode did not restore engine priority');
  for(const startup_mode of ['app','farm']){const mode=await request({action:'settings',values:{startup_mode}});if(!mode.ok||mode.data.settings.startup_mode!==startup_mode)throw new Error('Startup mode persistence failed');}
  const start=await request({action:'start'});if(start.ok)throw new Error('Unauthenticated farming must be blocked');
  const legacyPid=engine.child.pid;
  const added=await request({action:'account_add'}),newId=added.data?.active_account_id;
  if(!newId||newId==='default'||engine.child.pid===legacyPid)throw new Error('Independent account process was not created');
  const ownQueue=await request({action:'queue',items:['World of Tanks']});
  if(ownQueue.data.queue[0]!=='World of Tanks')throw new Error('New account list failed');
  await request({action:'account_select',account_id:'default'});
  const legacy=await request({action:'snapshot'});if(legacy.data.queue[0]!=='Rust'||legacy.data.accounts.length!==2)throw new Error('Account isolation failed');
  await window.webContents.executeJavaScript("refresh(true).then(()=>navigate('accounts'))");
  if(await window.webContents.executeJavaScript("document.querySelectorAll('.account-card').length")!==2)throw new Error('Account cards missing');
  const cards=await window.webContents.executeJavaScript("Array.from(document.querySelectorAll('.account-card'),card=>card.innerText)");
  if(!cards.every((card,i)=>card.includes('PID '+accounts.get(legacy.data.accounts[i].id).engine.child.pid)))throw new Error('Account card PID mismatch');
  fs.writeFileSync(path.join(smokeDir,'accounts.png'),(await window.webContents.capturePage()).toPNG());
  await request({action:'queue',items:[]});
  if(process.argv.includes('--smoke-catalog')){
   for(const route of ['games','pointsPage']){
    await window.webContents.executeJavaScript(`refresh(true).then(async()=>{navigate(${JSON.stringify(route)});document.querySelector('#add-input').value='World Of Tanks';await search('World Of Tanks');})`);
    const first=await window.webContents.executeJavaScript("document.querySelector('[data-suggestion=\"0\"]')?.textContent");
    if(first!=='World of Tanks')throw new Error('Live category search failed in '+route);
    await window.webContents.executeJavaScript('addItem(suggestions[0].name)');
    const snapshot=await engine.request({action:'snapshot'}),key=route==='games'?'queue':'points_games';
    if(!snapshot.data[key].includes('World of Tanks'))throw new Error('Adding game failed in '+route);
   }
   await request({action:'queue',items:[]});await request({action:'points_games',items:[]});
  }
  await window.webContents.executeJavaScript("refresh(true).then(()=>navigate('settings'))");
  if(!await window.webContents.executeJavaScript("Boolean(document.querySelector('[data-background-farm]'))"))throw new Error('Background mode control is missing');
  const updateGap=await window.webContents.executeJavaScript(`(()=>{
   const button=document.querySelector('#nyxor-check-updates');
   const devices=document.querySelector('#nyxor-devices');
   const layout=document.querySelector('.settings-layout');
   if(!button||!devices||!layout)return null;
   return [button.getBoundingClientRect().top-layout.getBoundingClientRect().bottom,
           devices.getBoundingClientRect().top-button.getBoundingClientRect().bottom];
  })()`);
  if(!updateGap||updateGap.some(gap=>Math.round(gap)<16))throw new Error('Update button spacing: '+JSON.stringify(updateGap));
  await new Promise(resolve=>setTimeout(resolve,600));
  fs.writeFileSync(path.join(smokeDir,'first-launch.png'),(await window.webContents.capturePage()).toPNG());
  if(process.argv.includes('--smoke-login')){
   const launch=login.launch.bind(login);login.launch=()=>launch(false);
   const pending=await request({action:'auth'});if(!pending.ok||pending.data.auth.status!=='browser_pending')throw new Error('Browser login did not enter pending state');
   const until=Date.now()+25000;
   while(!login.protocol&&Date.now()<until)await new Promise(resolve=>setTimeout(resolve,100));
   if(!login.protocol)throw new Error('Native login browser did not open');
   await window.webContents.executeJavaScript("refresh(true).then(()=>navigate('settings'))");
   await new Promise(resolve=>setTimeout(resolve,400));
   if(!await window.webContents.executeJavaScript("Boolean(document.querySelector('#cancel-auth'))"))throw new Error('Cancel login control is missing');
   fs.writeFileSync(path.join(smokeDir,'connect-twitch.png'),(await window.webContents.capturePage()).toPNG());
   const cancelled=await request({action:'cancel_auth'});
   if(!cancelled.ok||cancelled.data.auth.status!=='idle'||cancelled.data.authenticated||login.protocol)throw new Error('Browser login cancellation failed');
   const logout=await request({action:'logout'});if(!logout.ok||fs.existsSync(login.profile))throw new Error('Owned profile logout cleanup failed');
  }
  await window.loadURL('nyxor://app/index.html?demo=1');
  await window.webContents.executeJavaScript('refresh(true)');
  while(!await window.webContents.executeJavaScript('Boolean(model)'))await new Promise(resolve=>setTimeout(resolve,150));
  await window.webContents.executeJavaScript(`demoState.settings.language='en';demoState.state.game_art_url='https://static-cdn.jtvnw.net/ttv-boxart/263490-144x192.jpg';refresh(true);`);
  await new Promise(resolve=>setTimeout(resolve,2000));
  const layout=await window.webContents.executeJavaScript(`({overflow:document.documentElement.scrollWidth>innerWidth,desktop:document.documentElement.classList.contains('desktop-app'),sidebar:document.querySelector('#nav').getBoundingClientRect().width,separate:(()=>{const b=document.querySelector('#account-button').getBoundingClientRect(),s=document.querySelector('.page-head .status').getBoundingClientRect();return s.right+12<=b.left})(),moon:(()=>{const b=document.querySelector('#account-button').getBoundingClientRect(),i=document.querySelector('#account-button svg').getBoundingClientRect();return Math.abs(b.top+b.height/2-i.top-i.height/2)<1})()})`);
  if(layout.overflow||!layout.desktop||!layout.moon||!layout.separate||layout.sidebar<200)throw new Error('Desktop layout check failed: '+JSON.stringify(layout));
  fs.writeFileSync(path.join(smokeDir,'overview.png'),(await window.webContents.capturePage()).toPNG());
  for(const section of ['games','streamers','pointsPage','activity','settings','accounts']){
   await window.webContents.executeJavaScript(`navigate(${JSON.stringify(section)})`);
   await new Promise(resolve=>setTimeout(resolve,400));
   if(await window.webContents.executeJavaScript('document.documentElement.scrollWidth>innerWidth'))throw new Error(section+' overflows');
  }
  window.minimize();await new Promise(resolve=>setTimeout(resolve,300));
  if(window.isVisible())throw new Error('Minimize did not hide in the tray');
  tray.emit('click');await new Promise(resolve=>setTimeout(resolve,300));
  if(!window.isVisible()||window.isMinimized())throw new Error('Single tray click did not restore the window');
  window.close();
  if(window.isDestroyed())throw new Error('Closing the window destroyed the app');
  const afterClose=await request({action:'snapshot'});
  if(!afterClose.ok)throw new Error('Closing the window stopped the engine');
  const accountProcesses=[legacyPid,accounts.get(newId).engine.child.pid];
  const third=(await request({action:'account_add'})).data.active_account_id;
  const deleted=await request({action:'account_delete',ids:['default',third]});
  if(!deleted.ok||deleted.data.accounts.length!==1||deleted.data.active_account_id!==newId||deleted.data.queue[0]!=='World of Tanks')throw new Error('Bulk account deletion affected the surviving profile');
  if(fs.existsSync(path.join(accounts.root,'engine'))||fs.existsSync(path.join(accounts.root,'accounts',third)))throw new Error('Deleted account retained private data');
  if(!(await accounts.get(newId).engine.request({action:'snapshot'})).ok)throw new Error('Surviving engine stopped');
  const emptied=await request({action:'account_delete',ids:[newId]});
  if(!emptied.ok||emptied.data.accounts.length||emptied.data.active_account_id!==null)throw new Error('Last account deletion failed');
  const fresh=await request({action:'account_add'});
  if(!fresh.ok||fresh.data.accounts.length!==1||fresh.data.queue.length||fresh.data.authenticated)throw new Error('New account after deletion reused private data');
  if(errors.length)throw new Error('Renderer errors: '+errors.join('; '));
  fs.writeFileSync(path.join(smokeDir,'result.json'),JSON.stringify({ok:true,layout,errors,updateGap,window:{workArea:nativeArea,content},engine:status.data.platform,accountProcesses,checks:['bulk deletion preserves surviving account process and private data','last-account deletion and fresh account creation','window content fits selected display work area','startup modes persist','persistent queue','energy setting','unauthenticated start blocked','seven sections','independent account processes and queues','account cards','centered moon','status/settings controls separated','no horizontal overflow','tray status','minimize to tray and single-click restore','resource mode lowers and restores engine priority','close to tray keeps engine alive','normal power blocker and eco release',...(process.argv.includes('--smoke-login')?['native Chrome login pending','cancel login closes owned Chrome','logout removes owned profile']:[]),...(process.argv.includes('--smoke-catalog')?['live World of Tanks search and add in Games and Points without an account']:[])]},null,2));
 }catch(error){fs.writeFileSync(path.join(smokeDir,'result.json'),JSON.stringify({ok:false,error:error.stack,errors},null,2));process.exitCode=1;}
 finally{app.quit();}
}
async function renewBackground(root,generation,id){
 const plan=readPlan(root);
 if(!plan||plan.suspended||plan.generation!==generation||!plan.profiles.includes(id))return app.exit(1);
 const profile=engineRoot(root,id);
 const previous=JSON.parse(fs.readFileSync(path.join(profile,'browser-session.json'),'utf8'));
 const temporaryProfile=path.join(profile,'renewal-user-data');
 fs.mkdirSync(temporaryProfile,{recursive:true});
 app.setPath('userData',temporaryProfile);
 app.on('window-all-closed',()=>{});
 await app.whenReady();
 const renewal=createRenewal(profile,{BrowserWindow,session});
 const fresh=await renewal.renew(previous);
 process.stdout.write(JSON.stringify(fresh),()=>app.exit(0));
}
const renewIndex=process.argv.indexOf('--background-renew');
if(renewIndex!==-1){
 renewBackground(...process.argv.slice(renewIndex+1)).catch(()=>app.exit(1));
}
else if(!app.requestSingleInstanceLock())app.quit();
else{
 app.on('second-instance',(_event,args)=>{if(args.includes('--quit-for-update'))app.quit();else if(window)show();});
 if(process.argv.includes('--quit-for-update'))app.quit();
 else{
 app.whenReady().then(async()=>{
  const root=app.getPath('userData');
  const boot=process.argv.includes('--autostart');
  const plan=readPlan(root);
  accounts=new Accounts(root,(profileRoot,record)=>({
   engine:app.isPackaged?new Engine(workerExe,[...accountLabel(record),path.join(profileRoot,'engine')],{env:{...process.env,PYTHONUTF8:'1'}})
    :new Engine(process.env.NYXOR_PYTHON||'python',[path.join(__dirname,'backend.py'),path.join(profileRoot,'engine')],{env:{...process.env,PYTHONUTF8:'1'}}),
   createLogin:engine=>new TwitchLogin(profileRoot,engine,createRenewal(profileRoot,{BrowserWindow,session}))
  }));
  if(boot&&plan&&app.isPackaged){
   const activePlan=plan.suspended?savePlan(root,plan.profiles):plan;
   await launchBackground(root,activePlan,workerExe,process.execPath,accounts.index.profiles);
   return app.exit(0);
  }
  if(plan)backgroundPlan=writePlan(root,{...plan,suspended:true});
  const startShortcut=visible=>syncStartShortcut(app.getPath('appData'),process.execPath,shell,visible);
  if(app.isPackaged&&!smokeDir){
   try{startShortcut(true);}catch{/* The desktop shortcut still opens NYXOR. */}
  }
  protocol.handle('nyxor',incoming=>{
   const url=new URL(incoming.url),name=decodeURIComponent(url.pathname).replace(/^\//,'');
   if(url.host!=='app'||!['index.html','style.css','app.js','desktop.css','desktop-ui.js','dropdowns.js','release.js','release-ui.js','device-ui.js'].includes(name))return new Response('',{status:404});
   return net.fetch(pathToFileURL(path.join(ui,name)).href);
  });
  await accounts.initialize();engine=accounts.index.active?accounts.get().engine:null;login=accounts.index.active?accounts.get().login:null;
  const resumeFailed=await Promise.all((backgroundPlan?.profiles||[]).map(async id=>{
   if(!accounts.index.profiles.some(row=>row.id===id))return false;
   try{
    const result=await accounts.route({action:'start',account_id:id},requestFor);
    return !result.ok;
   }catch{return true;}
  }));
  deviceLink=require('./device-link.cjs').createDeviceLink(app.getPath('userData'),()=>lastSnapshot);
  if(!smokeDir)await deviceLink.restore();
  let switchingBackground=false;
  async function enterBackground(allowSelected){
   if(!app.isPackaged||smokeDir)throw new Error('Background mode requires the installed Windows app');
   if(switchingBackground)return;
   switchingBackground=true;
   const previousPlan=backgroundPlan;
   try{
    const state=await accounts.snapshot();
    const eligible=state.authenticated&&Boolean(state.queue?.length||state.streamers?.length||state.points_games?.length);
    const profiles=state.accounts.filter(row=>row.running).map(row=>row.id);
    if(allowSelected&&!profiles.length&&eligible)profiles.push(state.active_account_id);
    if(allowSelected&&!profiles.length&&!previousPlan)throw new Error(state.settings.language==='uk'
     ?'Підключи Twitch і додай гру або стрімера.'
     :'Connect Twitch and add a game or streamer first.');
    bootGeneration++;
    const nextPlan=savePlan(root,profiles);
    startShortcut(false);
    await launchBackground(root,nextPlan,workerExe,process.execPath,accounts.index.profiles);
    setImmediate(()=>app.quit());
   }catch(error){
    if(previousPlan)writePlan(root,previousPlan);else clearPlan(root);
    startShortcut(true);
    switchingBackground=false;
    throw error;
   }
  }
  ipcMain.handle('nyxor:request',async(event,payload)=>{
   try{
    if(event.sender!==window.webContents||event.senderFrame!==window.webContents.mainFrame||!event.senderFrame.url.startsWith('nyxor://app/index.html'))throw new Error('Untrusted request');
    const data=validate(payload);
    if(switchingBackground)throw new Error('NYXOR is switching to background mode');
    if(data.action==='background_start'){
     await enterBackground(true);
     return {ok:true,data:{}};
    }
    if(data.action==='background_disable'){
     clearPlan(root);
     backgroundPlan=null;
     return request({action:'snapshot'});
    }
    if(['device_status','device_offer','device_unlink'].includes(data.action))
     return {ok:true,data:await deviceLink.handle(data)};
    if(data.action==='update_check')return {ok:true,data:{update:await updater.check()}};
    if(data.action==='update_install'){
     await updater.install(data.version);
     return {ok:true,data:{}};
    }
    if(['stop','logout','restart','start','account_delete'].includes(data.action))bootGeneration++;
    if(data.action==='snapshot'&&lastSnapshot?.settings?.low_resource&&Date.now()-lastSnapshotAt<10000)
     return {ok:true,data:lastSnapshot};
    return await request(data);
   }catch(error){return {ok:false,error:error.message};}
  });
  const area=screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).workArea;
  window=new BrowserWindow({...displayBounds(area),show:false,backgroundColor:'#0c0b10',title:'NYXOR',icon:path.join(__dirname,'assets/nyxor.ico'),titleBarStyle:'hidden',titleBarOverlay:{color:'#0c0b10',symbolColor:'#c3b4d6',height:36},webPreferences:{preload:path.join(__dirname,'preload.cjs'),contextIsolation:true,nodeIntegration:false,sandbox:true}});
  Menu.setApplicationMenu(null);
  window.webContents.setWindowOpenHandler(()=>({action:'deny'}));
  window.webContents.on('will-navigate',(event,url)=>{if(!url.startsWith('nyxor://app/index.html'))event.preventDefault();});
  window.on('close',event=>{
   if(quitting)return;
   event.preventDefault();
   if(!backgroundPlan){window.hide();return;}
   void enterBackground(false).catch(error=>{
    void window.webContents.executeJavaScript(`toast(${JSON.stringify(error.message)})`).catch(()=>{});
   });
  });
  window.on('minimize',()=>{if(!quitting)window.hide();});
  tray=new Tray(nativeImage.createFromPath(path.join(__dirname,'assets/tray.png')));tray.on('click',show);
  syncStatus({running:false,settings:{language:'uk'}});
  await window.loadURL('nyxor://app/index.html');
  const initial=await request({action:'snapshot'}).catch(()=>null);
  async function startAtLogin() {
   const generation=bootGeneration;
   let retryIds;
   for(let attempt=0;attempt<4&&!quitting&&generation===bootGeneration;attempt++){
    const result=await accounts.autostart(process.argv,requestFor,retryIds);
    retryIds=result.retry;
    if(result.failed.length||result.started.length)show();
    if(!result.retry.length)return;
    await new Promise(resolve=>{const timer=setTimeout(resolve,15000*(attempt+1));timer.unref();});
   }
   if(!quitting)show();
  }
  if(initial?.ok){
   syncStatus(initial.data);
   // Reconcile persisted preference with the actual installed Windows application.
   try{startup(initial.data.settings.launch_on_boot===true);}catch{}
  }
  if(boot&&!smokeDir)void startAtLogin().catch(()=>{if(!quitting)show();});
  if(resumeFailed.some(Boolean)){
   const message=initial?.data?.settings?.language==='uk'
    ?'Не вдалося відновити фарм для деяких профілів. Перевір вхід Twitch і списки в «Акаунтах».'
    :'Farming could not resume for some profiles. Check Twitch sign-in and lists in Accounts.';
   await window.webContents.executeJavaScript(`toast(${JSON.stringify(message)})`).catch(()=>{});
  }
  if(smokeDir&&process.argv.includes('--wait-for-update'))fs.writeFileSync(path.join(smokeDir,'ready.json'),JSON.stringify({pid:process.pid,engine:engine.child.pid}));
  else if(smokeDir)await smoke();
  else{
   if(!process.argv.includes('--autostart'))show();
   const tick=async()=>{
    try{await accounts.maintain();await request({action:'snapshot'});}catch{
     if(powerId!==undefined){powerSaveBlocker.stop(powerId);powerId=undefined;}
     tray?.setToolTip('NYXOR · Engine stopped — reopen the app');
    }finally{if(!quitting)refreshTimer=setTimeout(tick,lastSnapshot?.settings?.low_resource?30000:10000);}
   };
   refreshTimer=setTimeout(tick,10000);
  }
 }).catch(error=>{if(smokeDir)fs.writeFileSync(path.join(smokeDir,'result.json'),JSON.stringify({ok:false,error:error.stack}));app.quit();});
 app.on('before-quit',event=>{
  if(quitting)return;
  event.preventDefault();quitting=true;clearInterval(refreshTimer);
  if(powerId!==undefined)powerSaveBlocker.stop(powerId);
  (async()=>{await deviceLink?.close();await accounts?.stopAll();})().finally(()=>{tray?.destroy();app.quit();});
 });
 app.on('window-all-closed',()=>{if(quitting)app.quit();});
 app.on('activate',()=>{if(window)show();});
 }
}
