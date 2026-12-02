/* 1.139.0: Controls for Servers, Cert Rollup, Chrome-only bars, and Glass web view.
   ASCII-only, strict ES5, idempotent, no HTML sinks. */
(function(){
  if(window.siteReportServers)return;
  window.siteReportServers=true;

  function toList(nl){return Array.prototype.slice.call(nl||[])}

  /* 1.149.4: Lazy per-host installed packages browser (Variant B; strict ES5, no HTML sinks) */
  var pkgStore=null;
  function unescTsv(s){
    if(!s||s.indexOf('\\')<0)return s||'';
    return s.replace(/\\(x3c|x3e|x23|\/|!|\\)/g,function(_m,c){return c==='x3c'?'<':(c==='x3e'?'>':(c==='x23'?'#':c))});
  }
  function loadPackages(){
    if(pkgStore)return pkgStore;
    pkgStore=Object.create(null);
    toList(document.querySelectorAll('script.sw-pkg-data')).forEach(function(el){
      var lines=(el.textContent||'').split('\n'),cur=null;
      for(var i=0;i<lines.length;i++){
        var ln=lines[i];
        if(!ln)continue;
        if(ln.charCodeAt(0)===35){
          cur=unescTsv(ln.slice(1));
          if(!pkgStore[cur])pkgStore[cur]=[];
        }else if(cur){
          var p=ln.split('\t');
          pkgStore[cur].push([
            unescTsv(p[0]||''),
            unescTsv(p[1]||''),
            unescTsv(p[2]||''),
            unescTsv(p[3]||''),
            unescTsv(p[4]||''),
            unescTsv(p[5]||'')
          ]);
        }
      }
    });
    return pkgStore;
  }
  function fmtNum(n){
    try{return Number(n).toLocaleString()}catch(e){return String(n)}
  }
  function chgWord(chg){
    if(chg==='new')return 'new added';
    if(chg==='upd')return 'updated changed';
    if(chg==='rem')return 'removed erased';
    return '';
  }
  function makeBadge(chg){
    var sp=document.createElement('span');
    if(chg==='new'){sp.className='pkg-badge pb-new';sp.textContent='+ New';return sp}
    if(chg==='upd'){sp.className='pkg-badge pb-upd';sp.textContent='\u21bb Updated';return sp}
    if(chg==='rem'){sp.className='pkg-badge pb-rem';sp.textContent='\u2212 Removed';return sp}
    return null;
  }
  function rpmPart(a,b){
    var pattern=/[0-9]+|[A-Za-z]+|[~^]/g;
    var as=a.match(pattern)||[],bs=b.match(pattern)||[];
    for(var i=0;i<Math.max(as.length,bs.length);i++){
      var x=as[i]||'',y=bs[i]||'';
      if(x===y)continue;
      if(x==='~'||y==='~')return x==='~'?-1:1;
      if(!x||!y)return x?1:-1;
      if(x==='^'||y==='^')return x==='^'?-1:1;
      var nx=/^[0-9]/.test(x),ny=/^[0-9]/.test(y);
      if(nx!==ny)return nx?1:-1;
      if(nx){
        x=x.replace(/^0+/,'');y=y.replace(/^0+/,'');
        if(x.length!==y.length)return x.length-y.length;
      }
      if(x!==y)return x<y?-1:1;
    }
    return 0;
  }
  function rpmEvr(a,b){
    var evr=/^(?:([0-9]+):)?([^-]*)(?:-([\s\S]*))?$/;
    var x=evr.exec(a),y=evr.exec(b);
    return rpmPart(x[1]||'0',y[1]||'0')||rpmPart(x[2],y[2])||rpmPart(x[3]||'',y[3]||'');
  }
  function renderPkgPanel(panel){
    var host=panel.getAttribute('data-pkg-host')||'';
    var all=(loadPackages()[host]||[]);
    var qEl=panel.querySelector('.pkg-q');
    var q=qEl?qEl.value.trim().toLowerCase():'';
    var chgOnly=panel._chgMode==='changed';
    var clr=panel.querySelector('.pkg-clear');
    if(clr)clr.hidden=!(q||chgOnly);

    var list=[];
    for(var i=0;i<all.length;i++){
      var r=all[i];
      if(chgOnly&&!r[4])continue;
      if(q){
        var hay=(r[0]+' '+r[1]+' '+r[2]+' '+r[3]+' '+r[5]+' '+chgWord(r[4])).toLowerCase();
        if(hay.indexOf(q)<0)continue;
      }
      list.push(r);
    }
    if(panel._sortCol!==null&&panel._sortCol!==undefined){
      var col=panel._sortCol;
      var dir=panel._sortDir||1;
      list.sort(function(a,b){
        var va=a[col]||'',vb=b[col]||'';
        var order;
        if(col===1)order=rpmEvr(va,vb);
        else{
          va=va.toLowerCase();vb=vb.toLowerCase();
          order=va<vb?-1:(va>vb?1:0);
        }
        if(order)return order*dir;
        var na=(a[0]||'').toLowerCase(),nb=(b[0]||'').toLowerCase();
        return na<nb?-1:(na>nb?1:0);
      });
    }
    var cnt=panel.querySelector('.pkg-count');
    if(cnt){
      var totalAll=parseInt(panel.getAttribute('data-pkg-total')||'0',10)||all.length;
      var capped=panel.getAttribute('data-pkg-capped')==='1'&&totalAll>all.length;
      cnt.textContent='Showing '+fmtNum(list.length)+' of '+fmtNum(all.length)+(capped?' ('+fmtNum(totalAll)+' total)':'');
    }
    var body=panel.querySelector('[data-pkg-body]');
    if(!body)return;
    while(body.firstChild)body.removeChild(body.firstChild);
    var frag=document.createDocumentFragment();
    if(!list.length){
      var er=document.createElement('tr');
      var ed=document.createElement('td');
      ed.colSpan=4;
      ed.className='pkg-empty';
      ed.textContent='No packages match "'+(q||'changed')+'".';
      er.appendChild(ed);
      frag.appendChild(er);
      body.appendChild(frag);
      return;
    }
    for(var k=0;k<list.length;k++){
      var t=list[k];
      var tr=document.createElement('tr');
      if(t[4])tr.className='chg-'+t[4];

      var td0=document.createElement('td');
      var cellN=document.createElement('div');
      cellN.className='pkg-cell-name';
      var spN=document.createElement('span');
      spN.className='pkg-n mono';
      spN.textContent=t[0];
      cellN.appendChild(spN);
      if(t[4]){
        var bd=makeBadge(t[4]);
        if(bd)cellN.appendChild(bd);
      }
      td0.appendChild(cellN);
      tr.appendChild(td0);

      var td1=document.createElement('td');
      td1.className='mono';
      td1.appendChild(document.createTextNode(t[1]));
      if(t[5]){
        var spOld=document.createElement('span');
        spOld.className='pkg-old mono';
        spOld.textContent='was '+t[5];
        td1.appendChild(spOld);
      }else if(t[4]==='rem'){
        var spRem=document.createElement('span');
        spRem.className='pkg-old';
        spRem.textContent='removed since last run';
        td1.appendChild(spRem);
      }
      tr.appendChild(td1);

      var td2=document.createElement('td');
      td2.className='pkg-arch mono';
      td2.textContent=t[2];
      tr.appendChild(td2);

      var td3=document.createElement('td');
      td3.className='pkg-dt mono';
      td3.textContent=t[3]||'-';
      tr.appendChild(td3);

      frag.appendChild(tr);
    }
    body.appendChild(frag);
  }
  function wirePkgPanel(panel){
    if(panel._pkgWired)return;
    panel._pkgWired=true;
    panel._chgMode='all';
    panel._sortCol=null;
    panel._sortDir=1;
    var qEl=panel.querySelector('.pkg-q');
    if(qEl)qEl.addEventListener('input',function(){renderPkgPanel(panel)});
    var segBtns=toList(panel.querySelectorAll('.pkg-btn'));
    segBtns.forEach(function(btn){
      btn.addEventListener('click',function(){
        panel._chgMode=btn.getAttribute('data-chg-mode')||'all';
        segBtns.forEach(function(b){b.setAttribute('aria-pressed',String(b===btn))});
        renderPkgPanel(panel);
      });
    });
    var clr=panel.querySelector('.pkg-clear');
    if(clr){
      clr.addEventListener('click',function(){
        if(qEl)qEl.value='';
        panel._chgMode='all';
        segBtns.forEach(function(b){b.setAttribute('aria-pressed',String(b.getAttribute('data-chg-mode')==='all'))});
        renderPkgPanel(panel);
      });
    }
    var sortBtns=toList(panel.querySelectorAll('th button[data-sort]'));
    sortBtns.forEach(function(btn){
      btn.parentNode.addEventListener('click',function(ev){if(!btn.contains(ev.target))btn.click()});
      btn.addEventListener('click',function(){
        var col=parseInt(btn.getAttribute('data-sort'),10);
        if(panel._sortCol===col)panel._sortDir=-panel._sortDir;
        else{panel._sortCol=col;panel._sortDir=1}
        sortBtns.forEach(function(b){
          var th=b.parentNode,sp=b.querySelector('.sort');
          if(b===btn){
            th.setAttribute('aria-sort',panel._sortDir===1?'ascending':'descending');
            if(sp)sp.textContent=panel._sortDir===1?'\u25b2':'\u25bc';
          }else{
            th.removeAttribute('aria-sort');
            if(sp)sp.textContent='\u2195';
          }
        });
        renderPkgPanel(panel);
      });
    });
  }
  function syncRowOpen(row, packages){
    var open=!!row._o;
    row.classList.toggle('is-open',open);
    var xr=row._x||row.nextElementSibling;
    var panel=xr&&xr.querySelector('.pkg-panel');
    if(xr&&open){
      var detail=xr.querySelector('.srv-det');
      if(detail)detail.open=true;
      if(panel&&packages){
        wirePkgPanel(panel);
        if(!panel._pkgRendered){panel._pkgRendered=true;renderPkgPanel(panel)}
      }
      if(panel)panel.hidden=!panel._pkgRendered;
    }
    var cue=row.querySelector('[data-cue-toggle]');
    if(cue){
      var ct=cue.querySelector('.cue-t');
      var lbl=cue.getAttribute(open&&panel&&panel._pkgRendered?'data-label-open':'data-label-closed');
      if(ct&&lbl)ct.textContent=lbl;
    }
  }

  function setup(){
    var api=window.siteReport;
    if(!api||!api.vis)return;

    /* Narrow-screen section jump select (800px and below) */
    var select=document.querySelector('.rail-sel');
    if(select){
      var mob=select.closest('.rail-mob');
      if(mob)mob.hidden=false;
      select.addEventListener('change',function(){
        var link=document.querySelector('.rail a[href="#'+select.value+'"],.nav a[href="#'+select.value+'"]');
        if(link){link.click();return}
        if(select.value==='top'){window.scrollTo(0,0);return}
        var target=document.getElementById(select.value);
        if(target){if(target.tagName==='DETAILS')target.open=true;target.scrollIntoView()}
      });
      var rail=document.querySelector('.rail');
      if(rail&&window.MutationObserver)new MutationObserver(function(){
        var current=rail.querySelector('a.on');
        if(current)select.value=current.hash.slice(1);
      }).observe(rail,{subtree:true,attributes:true,attributeFilter:['class']});
    }

    /* Server-first tables (standard & list-only) */
    toList(document.querySelectorAll('table.srv-tbl')).forEach(function(table){
      var sec=table.closest('.srv-sec');
      var tools=sec?sec.querySelector('.srv-tools'):null;
      var bulkToggle=false;
      function rows(){return toList(table.querySelectorAll('tbody>tr[data-sev]'))}
      function expand(){if(table._expand)table._expand()}
      function toggle(row,open){
        var button=row.querySelector('.xb');
        if(button&&open!==(button.getAttribute('aria-expanded')==='true'))button.click();
      }
      table.addEventListener('click',function(event){
        var row=event.target.closest('tr[data-sev]');
        if(!row||row.getAttribute('data-expandable')==='0')return;
        if(event.target.closest('.xb')){
          var packages=!bulkToggle;
          setTimeout(function(){syncRowOpen(row,packages)},0);
        }else if(event.target.closest('[data-cue-toggle]')||!event.target.closest('a,button,input,select,label,summary')){
          var panel=row._x&&row._x.querySelector('.pkg-panel');
          if(row._o&&panel&&!panel._pkgRendered&&event.target.closest('[data-cue-toggle]')){
            syncRowOpen(row,true);
            return;
          }
          var xb=row.querySelector('.xb');
          if(xb)xb.click();
        }
      });
      if(tools){
        toList(tools.querySelectorAll('.srv-exp,.srv-col')).forEach(function(button){
          button.hidden=false;
          button.addEventListener('click',function(){
            var open=button.classList.contains('srv-exp');
            if(open){table._open=true;expand();api.rowsChanged()}
            bulkToggle=true;
            try{
              rows().forEach(function(row){if(row.getAttribute('data-expandable')!=='0'&&(!open||!row.hidden))toggle(row,open)});
            }finally{bulkToggle=false}
          });
        });
        function nodeText(node){return typeof node==='string'?node:node.slice(1).map(nodeText).join('')}
        var inp=tools.querySelector('.filter');
        if(inp){
          inp.hidden=false;
          inp.addEventListener('input',function(){
            var query=this.value.trim().toLowerCase();
            if(!query)return;
            rows().forEach(function(row){
              if(!row._f)return;
              if(row._srvText===undefined){
                var detail=row._detail?JSON.parse(row._detail.textContent)[1].map(nodeText).join(''):
                  row._x?row._x.textContent:'';
                row._srvText=detail.toLowerCase();
              }
              if(row._srvText.indexOf(query)>=0){row._f=false;api.vis(row)}
            });
            api.rowsChanged();
          });
        }
        var group=tools.parentNode.querySelector('.pt-sev:not(.srv-severity)');
        if(group&&group.parentNode)group.parentNode.removeChild(group);
        var picker=tools.parentNode.querySelector('.srv-severity');
        if(picker){
          picker.hidden=false;
          picker.addEventListener('click',function(event){
            var button=event.target.closest('button');
            if(!button)return;
            expand();
            var severity=button.getAttribute('data-sev')||'';
            var wantChg=button.getAttribute('data-changed')==='1';
            table._cf=!!(severity||wantChg);
            toList(picker.querySelectorAll('button')).forEach(function(b){b.setAttribute('aria-pressed',String(b===button))});
            rows().forEach(function(row){
              if(wantChg)row._sv=row.getAttribute('data-changed')!=='1';
              else row._sv=!!severity&&row.getAttribute('data-sev')!==severity;
              api.vis(row);
            });
            api.rowsChanged();
          });
        }
      }
    });

    /* Step 12: Certificate host rollup -> click host to filter certificate tables below */
    toList(document.querySelectorAll('[data-cert-rollup]')).forEach(function(sec){
      var items=toList(sec.querySelectorAll('.srv-rollup-item'));
      var qInp=sec.querySelector('.srv-rollup-q');
      var clr=sec.querySelector('.srv-rollup-clear');
      var sevBar=sec.querySelector('.srv-rollup-sev');
      var selectedHost='';
      var selectedSev='';
      var query='';

      function certRows(){return toList(document.querySelectorAll('table[data-cert-table] tbody>tr[data-host]'))}

      function filterRollup(){
        items.forEach(function(it){
          var okSev=!selectedSev||it.getAttribute('data-sev')===selectedSev;
          var okQ=!query||it.textContent.toLowerCase().indexOf(query)>=0;
          it.hidden=!(okSev&&okQ);
        });
      }

      function applyHostFilter(host){
        selectedHost=host;
        items.forEach(function(it){
          var on=!!host&&it.getAttribute('data-host')===host;
          it.setAttribute('aria-pressed',String(on));
          var act=it.querySelector('.srv-rollup-act');
          if(act)act.textContent=on?'Showing (click to clear)':'Filter table ->';
        });
        if(clr)clr.hidden=!host;
        // Certificate and native infrastructure tables have no outage timeline.
        // Its external-filter input composes with the table search and severity chips.
        toList(document.querySelectorAll('table')).forEach(function(table){
          if(!table.hasAttribute('data-cert-table'))return;
          table._otFree=!!host;
          if(host&&table._expand)table._expand();
        });
        certRows().forEach(function(row){
          row._ot=!!host&&row.getAttribute('data-host')!==host;
          api.vis(row);
        });
        api.rowsChanged();
      }

      items.forEach(function(it){
        it.addEventListener('click',function(){
          var h=it.getAttribute('data-host')||'';
          applyHostFilter(selectedHost===h?'':h);
        });
      });
      if(clr){
        clr.addEventListener('click',function(){applyHostFilter('')});
      }
      if(qInp){
        qInp.hidden=false;
        qInp.addEventListener('input',function(){query=this.value.trim().toLowerCase();filterRollup()});
      }
      if(sevBar){
        sevBar.hidden=false;
        sevBar.addEventListener('click',function(ev){
          var b=ev.target.closest('button');
          if(!b)return;
          selectedSev=b.getAttribute('data-sev')||'';
          toList(sevBar.querySelectorAll('button')).forEach(function(x){x.setAttribute('aria-pressed',String(x===b))});
          filterRollup();
        });
      }
    });

    /* Chrome-only unified search, severity chips & expand/collapse (ONTAP, UCS, Netmap) */
    toList(document.querySelectorAll('[data-chrome-bar]')).forEach(function(bar){
      bar.hidden=false;
      var qInp=bar.querySelector('.srv-chrome-q');
      var shownEl=bar.querySelector('.srv-chrome-shown');
      var sevBar=bar.querySelector('.srv-chrome-sev');
      var curQ='';
      var curSev='';

      function allRows(){return toList(document.querySelectorAll('details.sec table tbody>tr[data-sev]'))}

      function applyChrome(){
        var total=0,vis=0;
        toList(document.querySelectorAll('details.sec table')).forEach(function(table){
          table._otFree=!!(curQ||curSev);
          if(table._otFree&&table._expand)table._expand();
        });
        allRows().forEach(function(row){
          total++;
          var matchSev=!curSev||row.getAttribute('data-sev')===curSev;
          var matchQ=!curQ||row.textContent.toLowerCase().indexOf(curQ)>=0;
          row._ot=!(matchSev&&matchQ);
          api.vis(row);
          if(matchSev&&matchQ){
            vis++;
            var d=row.closest('details.sec');
            if(d&&(curQ||curSev))d.open=true;
          }
        });
        if(shownEl)shownEl.textContent=(curQ||curSev)?(vis+' of '+total+' shown'):'';
        api.rowsChanged();
      }

      if(qInp){
        qInp.addEventListener('input',function(){curQ=this.value.trim().toLowerCase();applyChrome()});
      }
      if(sevBar){
        sevBar.addEventListener('click',function(ev){
          var b=ev.target.closest('button');
          if(!b)return;
          curSev=b.getAttribute('data-sev')||'';
          toList(sevBar.querySelectorAll('button')).forEach(function(x){x.setAttribute('aria-pressed',String(x===b))});
          applyChrome();
        });
      }
      toList(bar.querySelectorAll('.srv-chrome-exp,.srv-chrome-col')).forEach(function(btn){
        btn.addEventListener('click',function(){
          var open=btn.classList.contains('srv-chrome-exp');
          toList(document.querySelectorAll('details.sec')).forEach(function(d){d.open=open});
        });
      });
    });
    /* Host pills inside grouped summaries jump to and open that server row */
    toList(document.querySelectorAll('.host-pill[data-jump-host]')).forEach(function(a){
      a.addEventListener('click',function(ev){
        var href=a.getAttribute('href')||'';
        if(!href||href.charAt(0)!=='#')return;
        var target=document.getElementById(href.slice(1));
        if(!target)return;
        ev.preventDefault();
        var sec=target.closest('details.srv-sec');
        if(sec)sec.open=true;
        var tbl=target.closest('table.srv-tbl');
        if(tbl&&tbl._expand)tbl._expand();
        var xb=target.querySelector('.xb');
        if(xb&&xb.getAttribute('aria-expanded')!=='true')xb.click();
        target.scrollIntoView({block:'center'});
      });
    });
  }

  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',setup);
  else setup();
})();
