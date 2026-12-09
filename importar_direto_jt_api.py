#!/usr/bin/env python
"""Importa 1BD, 5CD e CSAT direto na JT_API (sem SQLite local)."""
from __future__ import annotations
import argparse, hashlib, json, os, re, sys, time
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
import requests
from dotenv import load_dotenv
from xlsx_reader import ler_aba, data_excel, normalizar

ROOT=Path(__file__).resolve().parent
ORLEAN=normalizar("ORLEAN DA SILVA DO NASCIMENTO")
COL_G=("base_chave","codigo","nome","uf","regional","rm","coordenador","supervisor","sc","tipo_sc","situacao")
COL_1=("id","data_avaliacao","remessa","ticket","entregue","base_original","base_chave","problema","horario_assinatura","data_registro","arquivo_origem")
COL_5=("id","data_relatorio","remessa","base_chave","base_original","dias_base","atraso","faixa","operacao","package_id","motivo","arquivo_origem","aba_origem")
COL_C=("id","ano","semana_numero","semana_id","semana_descricao","data_avaliacao","base_chave","base","codigo","uf","rm","coordenador","supervisor","sc","tipo_sc","avaliacao","ticket","tracking","categoria","arquivo_origem")

def api():
    load_dotenv(ROOT/'.env',override=False)
    url=os.getenv('JT_API_URL','').strip().rstrip('/')
    key=os.getenv('JT_API_KEY','').strip()
    if not url.startswith('https://') or not key: raise RuntimeError('JT_API_URL/JT_API_KEY ausentes no .env.')
    return url,key

def post(url,key,path,payload):
    for n in range(3):
        try: r=requests.post(url+path,headers={'X-API-Key':key},json=payload,timeout=120)
        except requests.RequestException as e:
            if n==2: raise RuntimeError(f'JT_API sem conexão: {type(e).__name__}.')
            time.sleep(2+n*2); continue
        if r.ok:
            try:return r.json()
            except ValueError:raise RuntimeError(f'{path} não retornou JSON.')
        if r.status_code in (408,429,500,502,503,504) and n<2: time.sleep(2+n*2); continue
        raise RuntimeError(f'JT_API {path}: HTTP {r.status_code}; resposta omitida.')
    raise RuntimeError('JT_API falhou após tentativas.')

def rows_query(url,key,sql,params=None):
    x=post(url,key,'/query',{'sql':sql,'params':params or []})
    if isinstance(x,list):return x
    if isinstance(x,dict):
        for k in ('rows','data','result','resultado','registros'):
            if isinstance(x.get(k),list):return x[k]
    raise RuntimeError('Formato inesperado no retorno de /query.')

def scalar(url,key,sql,params=None):
    rs=rows_query(url,key,sql,params)
    if not rs:return None
    return next(iter(rs[0].values())) if isinstance(rs[0],dict) else rs[0][0]

def send(url,key,table,columns,records,keycol,apply,create=False,batch=500):
    if not apply:
        print(f'PRÉVIA {table}: {len(records):,} registros; sem gravação.')
        return
    for start in range(0,len(records),batch):
        part=records[start:start+batch]
        post(url,key,'/import',{'tabela':table,'chave':[keycol],
             'registros':[dict(zip(columns,row)) for row in part],
             'criar_tabela':create and start==0,'adicionar_colunas':False})
        print(f'  {table}: {min(start+batch,len(records)):,}/{len(records):,}',flush=True)
    final=scalar(url,key,f'SELECT COUNT(*) AS n FROM public.{table}')
    if int(final or 0)<len(records):
        raise RuntimeError(f'Conferência {table} falhou: destino {final}, arquivo {len(records)}.')
    print(f'  conferência {table}: {int(final):,} linhas no destino',flush=True)

def aliases():
    p=ROOT/'aliases.json'
    if not p.exists():return {}
    return {normalizar(k):normalizar(v) for k,v in json.loads(p.read_text(encoding='utf-8')).items()}

def read_gest(path,als):
    groups=defaultdict(list)
    for i,r in enumerate(ler_aba(path,'Responsáveis atuais')):
        if i==0:
            expected={'A':'Nome da base','F':'Regional','G':'Estado','H':'Status atual','I':'Responsável da Região','J':'Coordenador','K':'Supervisor'}
            for c,x in expected.items():
                if normalizar(x) not in normalizar(r.get(c,'')): raise RuntimeError(f'Gestão: cabeçalho {c} não é {x!r}.')
            continue
        name=str(r.get('A') or '').strip()
        if not name:continue
        key0=normalizar(name); key=als.get(key0,key0)
        coord=str(r.get('J') or '').strip(); sup=str(r.get('K') or '').strip()
        groups[key].append((str(r.get('B') or '').strip(),name,str(r.get('G') or '').strip().upper(),
            str(r.get('F') or '').strip(),str(r.get('I') or '').strip(),coord,sup,coord or sup,
            'Coordenador' if coord else ('Supervisor' if sup else 'Sem S/C'),str(r.get('H') or '').strip()))
    out={}; conflicts=[]
    for k,vs in groups.items():
        attrib={(v[0],normalizar(v[4]),normalizar(v[5]),normalizar(v[6])) for v in vs}
        if len(attrib)>1: conflicts.append(k)
        else:out[k]=(k,*vs[0])
    if conflicts:raise RuntimeError('Gestão com conflito: '+', '.join(conflicts[:15]))
    rm={k:v[5] for k,v in out.items()}
    return list(out.values()),rm

def normdate(v):
    x=data_excel(v)
    return str(x)[:10]

def load1(path,als,cut):
    out=[]; rep=Counter(); bad=Counter()
    for i,r in enumerate(ler_aba(path,'明細_Detalhamento')):
        if i==0:continue
        rem=str(r.get('I') or '').strip()
        if not rem:continue
        try:d=normdate(r.get('G'))
        except Exception:bad['data_invalida']+=1;continue
        if d>cut:continue
        status=normalizar(r.get('K'))
        if status not in ('SIM','NAO'):bad['status_invalido']+=1;continue
        base=str(r.get('N') or '').strip(); bk=als.get(normalizar(base),normalizar(base))
        ticket=str(r.get('H') or '').strip(); ident=(d,ticket,rem,bk);rep[ident]+=1
        uid=hashlib.sha256('|'.join((*ident,str(rep[ident]))).encode()).hexdigest()
        out.append((uid,d,rem,ticket,1 if status=='SIM' else 0,base,bk,str(r.get('L') or ''),str(r.get('J') or ''),str(r.get('M') or ''),path.name))
    return out,bad

def load5(path,als,rm,cut):
    byid={}; bad=Counter()
    for tab in ('Dados históricos 历史数据','BD'):
        for i,r in enumerate(ler_aba(path,tab)):
            if i==0:continue
            rem=str(r.get('O') or '').strip();base=str(r.get('P') or '').strip()
            if not rem or not base:continue
            bk=als.get(normalizar(base),normalizar(base))
            if normalizar(rm.get(bk,''))!=ORLEAN:continue
            try:d=normdate(r.get('I'))
            except Exception:bad['data_invalida']+=1;continue
            if d>cut:continue
            uid=hashlib.sha256(f'5cd|{d}|{rem}|{bk}'.encode()).hexdigest()
            aging=None
            try:aging=float(r.get('C')) if str(r.get('C') or '').strip() not in ('#N/A','-') else None
            except (ValueError,TypeError):pass
            byid[uid]=(uid,d,rem,bk,base,aging,str(r.get('M') or '').strip(),str(r.get('D') or '').strip(),str(r.get('B') or '').strip(),str(r.get('N') or '').strip(),str(r.get('T') or '').strip(),path.name,tab)
    return list(byid.values()),bad

def loadcsat(path,gest,als,cutyear,cutweek):
    out=[]; rep=Counter(); stats=Counter()
    for i,r in enumerate(ler_aba(path,'BASE')):
        if i==0:
            for c,h in {'D':'WEEK','O':'BASE','S':'AVALIACAO'}.items():
                if normalizar(r.get(c,''))!=h:raise RuntimeError(f'CSAT: cabeçalho {c} inesperado.')
            continue
        rawweek=str(r.get('D') or '').strip()
        m=re.match(r'^W\s*(\d{1,2})',rawweek,re.I)
        if not m:stats['semana_invalida']+=1;continue
        w=int(m.group(1)); score=str(r.get('S') or '').strip()
        if w<1 or w>53 or score not in ('0','1'):stats['linha_invalida']+=1;continue
        base=str(r.get('O') or '').strip(); bk=als.get(normalizar(base),normalizar(base));g=gest.get(bk)
        if not g:stats['sem_gestao']+=1;continue
        if normalizar(g[5])!=ORLEAN:continue
        try:d=normdate(r.get('H'))
        except Exception:stats['data_invalida']+=1;continue
        year=int(d[:4])
        if (year,w)>(cutyear,cutweek):continue
        weekid=f'{year}-W{w:02d}';ticket=str(r.get('G') or '').strip();tracking=str(r.get('L') or '').strip()
        identity=(weekid,ticket,bk,tracking,d);rep[identity]+=1
        uid=hashlib.sha256(('csat|'+'|'.join(identity)+f'|{rep[identity]}').encode()).hexdigest()
        _,code,name,uf,_regional,rm,coord,sup,sc,kind,_situ=g
        out.append((uid,year,w,weekid,rawweek,d,bk,name,code,uf,rm,coord,sup,sc,kind,int(score),ticket,tracking,str(r.get('F') or '').strip(),path.name))
    return out,stats

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--gestao',default='dados/Gestão de colaboradores.xlsx')
    p.add_argument('--1bd',dest='f1',default='dados/【Resultado - Até 06-12】GP-Entregas Concluídas em 1BD 1BD妥投达成.xlsx')
    p.add_argument('--5cd',dest='f5',default='dados/08.12【TIKTOK - LM 5CD - D段 Diário】5CD超时可挽救包裹明细 08.12.xlsx')
    p.add_argument('--csat',default='dados/CSAT_GP_08_12_2026.xlsx')
    p.add_argument('--aplicar',action='store_true')
    p.add_argument('--confirmar-banco',default='')
    p.add_argument('--lote',type=int,default=500)
    a=p.parse_args()
    if not 10<=a.lote<=1000:raise RuntimeError('--lote deve ficar entre 10 e 1000.')
    paths=[ROOT/x for x in (a.gestao,a.f1,a.f5,a.csat)]
    for f in paths:
        if not f.is_file():raise FileNotFoundError(f'Arquivo não encontrado: {f}')
    als=aliases();gr,rm=read_gest(paths[0],als);gmap={x[0]:x for x in gr}
    r1,b1=load1(paths[1],als,'2026-11-29')
    r5,b5=load5(paths[2],als,rm,'2026-11-30')
    rc,bc=loadcsat(paths[3],gmap,als,2026,48)
    print(f'Arquivos lidos. Gestão {len(gr):,}; 1BD até 29/11 {len(r1):,}; 5CD até 30/11 {len(r5):,}; CSAT até W48/2026 {len(rc):,}.')
    if b1 or b5 or bc:print('Avisos de linhas ignoradas:',dict(b1),dict(b5),dict(bc))
    if not a.aplicar:print('Prévia apenas. Nada enviado.');return
    if a.confirmar_banco!='jt_indicadores':raise RuntimeError('Confirme com --confirmar-banco jt_indicadores.')
    url,key=api()
    db=scalar(url,key,'SELECT current_database() AS banco')
    if str(db)!='jt_indicadores':raise RuntimeError(f'Banco da API é {db!r}, esperado jt_indicadores. Nada gravado.')
    present={}
    for table in ('jt_1bd_gestao','jt_1bd_registros','jt_5cd_registros','jt_csat_registros'):
        exists=scalar(url,key,"SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema='public' AND table_name=%s",[table])
        present[table]=bool(int(exists or 0))
    send(url,key,'jt_1bd_gestao',COL_G,gr,'base_chave',True,not present['jt_1bd_gestao'],a.lote)
    send(url,key,'jt_1bd_registros',COL_1,r1,'id',True,not present['jt_1bd_registros'],a.lote)
    send(url,key,'jt_5cd_registros',COL_5,r5,'id',True,not present['jt_5cd_registros'],a.lote)
    send(url,key,'jt_csat_registros',COL_C,rc,'id',True,not present['jt_csat_registros'],a.lote)
    print('CARGA DIRETA JT_API CONCLUÍDA.')
if __name__=='__main__':
    try:main()
    except Exception as e:print(f'ERRO: {e}',file=sys.stderr);sys.exit(1)

