#!/usr/bin/env python3
"""Offline, dependency-free PDR step/stride evaluation for iPhone motion CSVs.

This tool is research support. Synthetic results are never labeled as device results.
"""
from __future__ import annotations
import argparse, csv, json, math, statistics
from pathlib import Path
from typing import Any

G = 9.80665
K_DEFAULT = 0.49
HEIGHT_CM_DEFAULT = 165
POSTURE_DEFAULT = "chest_front_two_hand"


def num(v: Any):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def read_csv(path: Path, acc_unit: str = "m/s2"):
    rows=[]
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader=csv.DictReader(f)
        if not reader.fieldnames: raise ValueError(f"CSV has no header: {path}")
        names={h.strip().lower():h for h in reader.fieldnames if h}
        time_is_ms = any(k in names for k in ("t_ms", "time_ms", "timestamp_ms"))
        def get(row, *aliases):
            for a in aliases:
                h=names.get(a.lower())
                if h is not None: return row.get(h)
            return None
        for r in reader:
            t=num(get(r,"t_ms","time_ms","timestamp_ms","time","t"))
            ax=num(get(r,"accgravityx","accgravity_x","acc_x","accx","ax"))
            ay=num(get(r,"accgravityy","accgravity_y","acc_y","accy","ay"))
            az=num(get(r,"accgravityz","accgravity_z","acc_z","accz","az"))
            if t is None or ax is None or ay is None or az is None: continue
            if acc_unit == "g": ax,ay,az=ax*G,ay*G,az*G
            gx=num(get(r,"gyroalpha","gyro_x","gyrox","rotationratealpha"))
            gy=num(get(r,"gyrobeta","gyro_y","gyroy","rotationratebeta"))
            gz=num(get(r,"gyrogamma","gyro_z","gyroz","rotationrategamma"))
            gt=num(get(r,"gt_step","ground_truth_step","step_gt"))
            gl=num(get(r,"gt_step_length_m","ground_truth_step_length_m"))
            gd=num(get(r,"gt_distance_m","ground_truth_distance_m"))
            rows.append({"t":t/1000.0 if time_is_ms else t,"a":[ax,ay,az],"gyr":[gx,gy,gz],"gt":gt,"gtlen":gl,"gtdist":gd})
    rows.sort(key=lambda x:x["t"])
    # Collapse duplicate timestamps while retaining one valid sensor row.
    clean=[]
    for r in rows:
        if clean and r["t"] <= clean[-1]["t"]: continue
        clean.append(r)
    if len(clean)<5: raise ValueError(f"Fewer than 5 usable acceleration rows in {path}; expected t_ms and accGravityX/Y/Z columns.")
    return clean


def merge_labels(rows, label_path: Path):
    """Attach sparse, independently annotated reference events to nearest sensor samples."""
    import bisect
    ts=[r["t"] for r in rows]
    for sensor_row in rows:sensor_row["gt"]=0
    with label_path.open("r",encoding="utf-8-sig",newline="") as f:
        reader=csv.DictReader(f)
        if not reader.fieldnames: raise ValueError(f"Label CSV has no header: {label_path}")
        names={h.strip().lower():h for h in reader.fieldnames if h}
        ms=any(k in names for k in ("t_ms","time_ms","timestamp_ms","event_time_ms"))
        event_count=0; distance=None; saw_gt_column=False
        for r in reader:
            def get(*keys):
                for k in keys:
                    h=names.get(k.lower())
                    if h is not None:return r.get(h)
                return None
            tm=num(get("t_ms","time_ms","timestamp_ms","event_time_ms","event_time_s","time_s"))
            step=num(get("gt_step","ground_truth_step","step"))
            if step is not None:saw_gt_column=True
            length=num(get("gt_step_length_m","ground_truth_step_length_m","step_length_m"))
            d=num(get("gt_distance_m","ground_truth_distance_m","total_distance_m"))
            if d is not None:distance=d
            if tm is None or (step is not None and step<=0):continue
            t=tm/1000 if ms else tm
            j=bisect.bisect_left(ts,t)
            choices=[i for i in (j-1,j) if 0<=i<len(rows)]
            if not choices:continue
            i=min(choices,key=lambda q:abs(ts[q]-t))
            if abs(ts[i]-t)>.15:continue
            rows[i]["gt"]=1
            if length is not None:rows[i]["gtlen"]=length
            event_count+=1
    if distance is not None:
        for r in rows:r["gtdist"]=distance
    if event_count==0 and distance is None and not saw_gt_column: raise ValueError(f"No reference events or zero-step annotation found in {label_path}.")
    return rows


def signal(rows, axis="mag"):
    if axis=="mag": return [math.sqrt(sum(x*x for x in r["a"])) for r in rows]
    return [r["a"][int(axis)] for r in rows]


def one_pole_lowpass(xs, ts, cutoff_hz=3.0):
    out=[]
    if not xs:return out
    y=xs[0]; out.append(y)
    for i in range(1,len(xs)):
        dt=max(1e-4,ts[i]-ts[i-1]); rc=1/(2*math.pi*cutoff_hz)
        alpha=dt/(rc+dt); y += alpha*(xs[i]-y); out.append(y)
    return out


def local_extrema(xs):
    peaks=[]; valleys=[]
    for i in range(1,len(xs)-1):
        if xs[i]>=xs[i-1] and xs[i]>xs[i+1]: peaks.append(i)
        if xs[i]<=xs[i-1] and xs[i]<xs[i+1]: valleys.append(i)
    return peaks,valleys


def events_fixed(rows, xs, threshold=10.8, reset=10.4, min_interval=.350):
    ev=[]; ready=True; last=-1e9
    for i,x in enumerate(xs):
        if x<reset: ready=True
        if x>threshold and ready and rows[i]["t"]-last>=min_interval:
            ev.append(i); last=rows[i]["t"]; ready=False
    return ev


def events_peakvalley(rows, xs, adaptive=False, gyro_gate=False):
    peaks,valleys=local_extrema(xs); accepted=[]; amps=[]; intervals=[]
    prev_peak=None
    gyro=[math.sqrt(sum((v or 0)**2 for v in r["gyr"])) if all(v is not None for v in r["gyr"]) else None for r in rows]
    gyro_f=one_pole_lowpass(gyro, [r["t"] for r in rows], 3) if all(v is not None for v in gyro) else None
    gp,gv=local_extrema(gyro_f) if gyro_f else ([],[])
    for p in peaks:
        prior=[v for v in valleys if v<p and (prev_peak is None or v>prev_peak)]
        if not prior: continue
        v=prior[-1]; dt=rows[p]["t"]-(rows[accepted[-1]]["t"] if accepted else rows[0]["t"])
        amp=xs[p]-xs[v]
        if adaptive and amps:
            med=statistics.median(amps[-8:]); min_amp=max(.12, .30*med)
            if intervals:
                period=statistics.median(intervals[-5:]); min_dt=max(.28,.45*period); max_dt=min(2.5,2.0*period)
            else: min_dt,max_dt=.28,2.5
        else:
            min_amp=.30; min_dt=.28; max_dt=2.5
        if amp<min_amp or dt<min_dt or dt>max_dt: continue
        if gyro_gate and gp:
            # Corroboration only when gyro shows periodic structure; never require it
            # in the chest-held condition where torso/phone rotation may be small.
            recent=[q for q in gp if abs(rows[q]["t"]-rows[p]["t"])<=.30]
            if gyro_f and statistics.pstdev(gyro_f[max(0,p-30):p+1])>.8 and not recent:
                continue
        accepted.append(p); amps.append(amp)
        if len(accepted)>1: intervals.append(rows[p]["t"]-rows[accepted[-2]]["t"])
        prev_peak=p
    return accepted


def step_amplitudes(rows, xs, ev):
    out=[]
    for j,i in enumerate(ev):
        left=ev[j-1] if j else max(0, next((k for k in range(i-1,-1,-1) if xs[k]==min(xs[max(0,i-30):i+1])),0))
        a=max(xs[left:i+1])-min(xs[left:i+1]) if i>left else 0
        out.append(max(0,a))
    return out


def stride_lengths(rows, xs, ev, method="weinberg", k=K_DEFAULT, model=None):
    amps=step_amplitudes(rows,xs,ev); lens=[]
    for j,i in enumerate(ev):
        prev=ev[j-1] if j else None
        dt=(rows[i]["t"]-rows[prev]["t"]) if prev is not None else .5
        freq=1/max(dt,.15); x=max(amps[j],.01)**.25
        if method=="linear" and model:
            val=model[0]+model[1]*x+model[2]*freq
        else: val=k*x
        lens.append(max(.25,min(1.20,val)))
    return lens,amps


def fit_stride_model(training_files, acc_unit="m/s2"):
    # Least-squares fit L=b0+b1*A^(1/4)+b2*f using labeled calibration steps.
    samples=[]
    for f in training_files:
        rows=read_csv(f,acc_unit); xs=one_pole_lowpass(signal(rows),[r["t"] for r in rows],3)
        ev=events_peakvalley(rows,xs,adaptive=True); amps=step_amplitudes(rows,xs,ev)
        labeled=[i for i,r in enumerate(rows) if r["gt"] is not None and r["gt"]>0 and r["gtlen"] is not None]
        used=set()
        pairs=[]
        for i in ev:
            cand=[(abs(rows[i]["t"]-rows[q]["t"]),q) for q in labeled if q not in used and abs(rows[i]["t"]-rows[q]["t"])<=.25]
            if cand:
                _,q=min(cand);used.add(q);pairs.append((i,len(pairs),rows[q]["gtlen"]))
        for j,(i,amp_idx,label) in enumerate(pairs):
            dt=rows[i]["t"]-rows[pairs[j-1][0]]["t"] if j else .5
            samples.append(([1, max(amps[amp_idx],.01)**.25,1/max(dt,.15)], label))
    if len(samples)<3:return None
    # 3x3 normal equations with Gaussian elimination
    A=[[sum(x[i]*x[j] for x,y in samples) for j in range(3)] for i in range(3)]
    b=[sum(x[i]*y for x,y in samples) for i in range(3)]
    for i in range(3):
        pivot=max(range(i,3),key=lambda r:abs(A[r][i]))
        if abs(A[pivot][i])<1e-10:return None
        A[i],A[pivot]=A[pivot],A[i]; b[i],b[pivot]=b[pivot],b[i]
        z=A[i][i]; A[i]=[v/z for v in A[i]]; b[i]/=z
        for r in range(3):
            if r==i:continue
            z=A[r][i]; A[r]=[A[r][c]-z*A[i][c] for c in range(3)]; b[r]-=z*b[i]
    return b


def ground_truth_events(rows):
    return [i for i,r in enumerate(rows) if r["gt"] is not None and r["gt"]>0]


def match_events(rows, detected, truth, tolerance=.25):
    used=set(); tp=0
    for d in detected:
        candidates=[(abs(rows[d]["t"]-rows[g]["t"]),j) for j,g in enumerate(truth) if j not in used and abs(rows[d]["t"]-rows[g]["t"])<=tolerance]
        if candidates:
            _,j=min(candidates); used.add(j); tp+=1
    return tp, len(detected)-tp, len(truth)-tp


def paired_event_indices(rows, detected, truth, tolerance=.25):
    used=set(); pairs=[]
    for di,d in enumerate(detected):
        candidates=[(abs(rows[d]["t"]-rows[g]["t"]),j) for j,g in enumerate(truth) if j not in used and abs(rows[d]["t"]-rows[g]["t"])<=tolerance]
        if candidates:
            _,j=min(candidates); used.add(j); pairs.append((di,j))
    return pairs


def metrics(rows, ev, lengths, ground_distance=None, tolerance=.25):
    gt_available=any(r["gt"] is not None for r in rows)
    truth=ground_truth_events(rows)
    if gt_available:
        tp,fp,fn=match_events(rows,ev,truth,tolerance)
        p=tp/(tp+fp) if tp+fp else (1.0 if not truth else 0.0)
        r=tp/(tp+fn) if tp+fn else (1.0 if not ev else 0.0)
        f1=2*p*r/(p+r) if p+r else 0
    else:
        tp=fp=fn=p=r=f1=None
    duration=max(rows[-1]["t"]-rows[0]["t"],1e-6)
    pairs=[(di,gi) for di,gi in paired_event_indices(rows,ev,truth,tolerance) if rows[truth[gi]]["gtlen"] is not None]
    errs=[lengths[di]-rows[truth[gi]]["gtlen"] for di,gi in pairs]
    dist=sum(lengths)
    if ground_distance is None:
        gdvals=[r["gtdist"] for r in rows if r["gtdist"] is not None]; ground_distance=gdvals[-1] if gdvals else None
    return {"detected_steps":len(ev),"gt_steps":len(truth) if gt_available else None,"TP":tp,"FP":fp,"FN":fn,"precision":p,"recall":r,"F1":f1,"false_steps_per_min":fp/(duration/60) if fp is not None else None,"estimated_distance_m":dist,"ground_truth_distance_m":ground_distance,"distance_abs_error_m":abs(dist-ground_distance) if ground_distance is not None else None,"distance_relative_error_pct":abs(dist-ground_distance)/ground_distance*100 if ground_distance else None,"step_length_MAE_m":sum(abs(x) for x in errs)/len(errs) if errs else None,"step_length_RMSE_m":math.sqrt(sum(x*x for x in errs)/len(errs)) if errs else None,"n_step_lengths_compared":len(errs)}


def esc(s): return str(s).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
def svg_line(path,title,xlabel,ylabel,series,width=1000,height=520):
    allx=[x for _,pts,_ in series for x,y in pts]; ally=[y for _,pts,_ in series for x,y in pts]
    if not allx or not ally:return
    xmin,xmax=min(allx),max(allx); ymin,ymax=min(ally),max(ally)
    if xmax==xmin:xmax=xmin+1
    if ymax==ymin:ymax=ymin+1
    pad=(ymax-ymin)*.08; ymin-=pad; ymax+=pad
    L,R,T,B=80,25,55,70; W=width-L-R; H=height-T-B
    X=lambda x:L+(x-xmin)/(xmax-xmin)*W
    Y=lambda y:T+(ymax-y)/(ymax-ymin)*H
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">','<rect width="100%" height="100%" fill="white"/>',f'<text x="{width/2}" y="28" text-anchor="middle" font-size="20" font-family="sans-serif">{esc(title)}</text>']
    for j in range(6):
        val=ymin+(ymax-ymin)*j/5; y=Y(val)
        out += [f'<line x1="{L}" y1="{y:.1f}" x2="{width-R}" y2="{y:.1f}" stroke="#ddd"/>',f'<text x="{L-8}" y="{y+4:.1f}" text-anchor="end" font-size="12" font-family="sans-serif">{val:.2f}</text>']
    out += [f'<line x1="{L}" y1="{T}" x2="{L}" y2="{height-B}" stroke="#333"/>',f'<line x1="{L}" y1="{height-B}" x2="{width-R}" y2="{height-B}" stroke="#333"/>',f'<text x="{width/2}" y="{height-18}" text-anchor="middle" font-size="14" font-family="sans-serif">{esc(xlabel)}</text>',f'<text x="18" y="{height/2}" transform="rotate(-90 18 {height/2})" text-anchor="middle" font-size="14" font-family="sans-serif">{esc(ylabel)}</text>']
    colors=["#2563eb","#dc2626","#16a34a","#9333ea","#ea580c"]
    for si,(name,pts,kind) in enumerate(series):
        color=colors[si%len(colors)]
        if kind=="line": out.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="'+" ".join(f'{X(x):.1f},{Y(y):.1f}' for x,y in pts)+'"/>')
        else:
            for x,y in pts: out.append(f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="4" fill="{color}"/>')
        ly=42+si*18; out += [f'<line x1="{width-230}" y1="{ly}" x2="{width-208}" y2="{ly}" stroke="{color}" stroke-width="3"/>',f'<text x="{width-202}" y="{ly+4}" font-size="12" font-family="sans-serif">{esc(name)}</text>']
    out.append('</svg>'); path.write_text("\n".join(out),encoding="utf-8")


def make_plots(rows, results, outdir, stem):
    ts=[r["t"] for r in rows]; raw=signal(rows); filt=one_pole_lowpass(raw,ts,3)
    series=[("raw |a|",list(zip(ts,raw)),"line"),("3 Hz low-pass",list(zip(ts,filt)),"line")]
    first=results.get("A_current_fixed",{}).get("events",[]); best=results.get("D_adaptive_PV",{}).get("events",[])
    series += [("A detected",[(rows[i]["t"],raw[i]) for i in first],"points"),("D detected",[(rows[i]["t"],raw[i]) for i in best],"points")]
    svg_line(outdir/f"{stem}_signal_events.svg","Acceleration magnitude and detected steps","Time (s)","Magnitude (m/s²)",series)
    names=list(results); vals=[results[n]["metrics"]["detected_steps"] for n in names]
    svg_line(outdir/f"{stem}_step_counts.svg","Detected step counts by method","Method index", "Steps",[(n,list(enumerate([(i,v) for i,v in enumerate(vals)])),"points") for n in []]) if False else None
    svg_bars(outdir/f"{stem}_step_counts.svg","Detected step counts by method",names,vals,"Detected steps")
    mnames=[n for n in names if results[n]["metrics"]["distance_abs_error_m"] is not None]
    errs=[results[n]["metrics"]["distance_abs_error_m"] for n in mnames]
    if mnames: svg_bars(outdir/f"{stem}_distance_error.svg","Absolute distance error by method",mnames,errs,"Error (m)")
    gtlen=[r["gtlen"] for r in rows if r["gtlen"] is not None]
    if gtlen:
        # Compare baseline, preferred adaptive detector, and reference step lengths.
        stride_series=[]; truth_by_ordinal={}
        for name in ("A_current_fixed","D_adaptive_PV","E_adaptive_PV_stride"):
            ev=results[name]["events"]; pairs=paired_event_indices(rows,ev,ground_truth_events(rows))
            pts=[]
            for di,gi in pairs:
                gtidx=ground_truth_events(rows)[gi]; ordinal=sum(1 for q in ground_truth_events(rows)[:gi+1] if rows[q]["gtlen"] is not None)
                if rows[gtidx]["gtlen"] is not None:
                    truth_by_ordinal[ordinal]=rows[gtidx]["gtlen"]; pts.append((ordinal,results[name]["lengths"][di]))
            if pts: stride_series.append((name,pts,"line"))
        n=max(truth_by_ordinal) if truth_by_ordinal else 0
        if n:
            stride_series.append(("measured",sorted(truth_by_ordinal.items()),"line"))
            svg_line(outdir/f"{stem}_stride_comparison.svg","Estimated vs measured step length","Step index","Length (m)",stride_series)
            for metric in ("step_length_MAE_m","step_length_RMSE_m"):
                valid=[n for n in names if results[n]["metrics"][metric] is not None]
                if valid: svg_bars(outdir/f"{stem}_{metric}.svg",metric.replace("_"," "),valid,[results[n]["metrics"][metric] for n in valid],"Error (m)")
    if mnames:
        svg_bars(outdir/f"{stem}_method_errors.svg","Absolute distance error by method",mnames,errs,"Error (m)")
        gd=results[mnames[0]]["metrics"]["ground_truth_distance_m"]
        svg_bars(outdir/f"{stem}_distance_estimate_vs_measured.svg","Estimated vs measured total distance",mnames+["measured"],[results[n]["metrics"]["estimated_distance_m"] for n in mnames]+[gd],"Distance (m)")


def svg_bars(path,title,labels,values,ylabel):
    width=1000;height=520; L,R,T,B=85,25,55,85; W=width-L-R; H=height-T-B; mx=max(values+[1e-9])*1.15
    bw=min(90,W/max(1,len(values))*.52); gap=W/max(1,len(values))
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"><rect width="100%" height="100%" fill="white"/><text x="{width/2}" y="28" text-anchor="middle" font-size="20" font-family="sans-serif">{esc(title)}</text>']
    for j in range(6):
        v=mx*j/5;y=T+H-(v/mx)*H;out += [f'<line x1="{L}" y1="{y:.1f}" x2="{width-R}" y2="{y:.1f}" stroke="#ddd"/>',f'<text x="{L-8}" y="{y+4:.1f}" text-anchor="end" font-size="12">{v:.2f}</text>']
    for i,(lab,val) in enumerate(zip(labels,values)):
        x=L+gap*i+(gap-bw)/2; bh=val/mx*H;y=T+H-bh
        out += [f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="#4387d3"/>',f'<text x="{x+bw/2:.1f}" y="{height-B+18}" text-anchor="middle" font-size="12">{esc(lab)}</text>',f'<text x="{x+bw/2:.1f}" y="{y-6:.1f}" text-anchor="middle" font-size="12">{val:.2f}</text>']
    out += [f'<text x="20" y="{height/2}" transform="rotate(-90 20 {height/2})" text-anchor="middle" font-size="14">{esc(ylabel)}</text>','</svg>'];path.write_text("\n".join(out),encoding="utf-8")


def methods_for(rows,k=K_DEFAULT,model=None):
    raw=signal(rows); ts=[r["t"] for r in rows]; filt=one_pole_lowpass(raw,ts,3.0)
    configs={"A_current_fixed":(raw,events_fixed(rows,raw),"weinberg"),"B_filtered_fixed":(filt,events_fixed(rows,filt,threshold=10.8,reset=10.4),"weinberg"),"C_peak_valley":(filt,events_peakvalley(rows,filt,False),"weinberg"),"D_adaptive_PV":(filt,events_peakvalley(rows,filt,True),"weinberg"),"E_adaptive_PV_stride":(filt,events_peakvalley(rows,filt,True,True),"linear" if model else "weinberg")}
    result={}
    for name,(xs,ev,sm) in configs.items():
        lengths,amps=stride_lengths(rows,xs,ev,sm,k,model)
        result[name]={"events":ev,"lengths":lengths,"amplitudes":amps,"metrics":metrics(rows,ev,lengths)}
    return result


def generate_synthetic(outdir,seed=17):
    import random
    rng=random.Random(seed); outdir.mkdir(parents=True,exist_ok=True)
    scenarios=[("normal",1.9,0.62,25,False),("slow",1.05,0.52,25,False),("changing",1.2,0.55,30,True),("shake_only",1.7,0.0,0,False)]
    for name,freq,step_len,nsteps,change in scenarios:
        rate=50.; duration=(nsteps/freq if nsteps else 30.); N=int(duration*rate)+1
        def phase_at(t):
            if not change:return 2*math.pi*freq*t
            return 2*math.pi*(freq*t + .30*freq*duration/math.pi*(1-math.cos(math.pi*t/duration)))
        step_times=[]
        for j in range(1,nsteps+1):
            target=2*math.pi*j; lo=0.; hi=duration
            for _ in range(32):
                mid=(lo+hi)/2
                if phase_at(mid)<target:lo=mid
                else:hi=mid
            step_times.append((lo+hi)/2)
        rows=[]
        for i in range(N):
            t=i/rate
            if name=="shake_only":
                # Deliberately periodic hand motion: hard case, but zero true walking.
                wave=2.0*math.cos(2*math.pi*freq*t)+.18*rng.gauss(0,1)
                ax=.10*rng.gauss(0,1); ay=.15*rng.gauss(0,1); az=G+wave
                gt=0; gtlen=""
            else:
                amp=1.45 if name!="slow" else .55
                phase=phase_at(t)
                wave=amp*math.cos(phase)+.10*rng.gauss(0,1)
                ax=.18*math.sin(phase+.5)+.12*rng.gauss(0,1); ay=.1*rng.gauss(0,1); az=G+wave
                # Label the positive crest of each simulated step cycle.
                closest=min(range(len(step_times)),key=lambda j:abs(step_times[j]-t)) if step_times else -1
                gt=int(closest>=0 and abs(step_times[closest]-t)<.010)
                gtlen=step_len if gt else ""
            gyro=[.04*math.sin(phase_at(t))+.02*rng.gauss(0,1),.06*math.sin(phase_at(t)+.4)+.02*rng.gauss(0,1),.08*math.sin(phase_at(t))+.02*rng.gauss(0,1)]
            truth_distance=round(nsteps*step_len,4)
            rows.append([round(t*1000,1),ax,ay,az,ax,ay,az,*gyro,"", "", "", "",gt,gtlen,truth_distance])
        p=outdir/f"synthetic_{name}.csv"
        with p.open("w",encoding="utf-8-sig",newline="") as f:
            w=csv.writer(f);w.writerow(["t_ms","accGravityX","accGravityY","accGravityZ","accX","accY","accZ","gyroAlpha","gyroBeta","gyroGamma","orientationAlpha","orientationBeta","orientationGamma","compassHeading","gt_step","gt_step_length_m","gt_distance_m"]);w.writerows(rows)
        (outdir/f"synthetic_{name}.json").write_text(json.dumps({"data_source":"SYNTHETIC_NOT_IPHONE","condition":name,"seed":seed,"sampling_hz":rate,"height_cm":165,"phone_posture":POSTURE_DEFAULT,"true_step_count":nsteps,"true_distance_m":round(nsteps*step_len,4),"description":"Artificial generated signal for code-path checks only; not evidence of iPhone accuracy."},indent=2),encoding="utf-8")


def process_file(path,outdir,args,model=None):
    rows=read_csv(path,args.acc_unit)
    label_path=None
    if getattr(args,"labels",None):label_path=Path(args.labels)
    elif getattr(args,"labels_dir",None):label_path=Path(args.labels_dir)/(path.stem+".csv")
    if label_path and label_path.exists():rows=merge_labels(rows,label_path)
    elif label_path and not label_path.exists():raise FileNotFoundError(f"Reference labels not found: {label_path}")
    res=methods_for(rows,args.k,model)
    gtd=next((r["gtdist"] for r in reversed(rows) if r["gtdist"] is not None),None)
    if gtd is not None:
        for v in res.values():v["metrics"]["ground_truth_distance_m"]=gtd;v["metrics"]["distance_abs_error_m"]=abs(v["metrics"]["estimated_distance_m"]-gtd);v["metrics"]["distance_relative_error_pct"]=abs(v["metrics"]["estimated_distance_m"]-gtd)/gtd*100 if gtd else None
    stem=path.stem
    make_plots(rows,res,outdir,stem)
    out=[]
    for n,v in res.items():
        m=v["metrics"].copy();m.update({"file":path.name,"method":n,"data_source":args.data_source,"height_cm":args.height_cm,"phone_posture":args.phone_posture})
        out.append(m)
    with (outdir/f"{stem}_metrics.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(out[0]));w.writeheader();w.writerows(out)
    return out


def main():
    ap=argparse.ArgumentParser(description="Offline PDR detector/stride comparison; no external sensor required.")
    sub=ap.add_subparsers(dest="cmd",required=True)
    sim=sub.add_parser("simulate",help="Generate clearly labeled synthetic CSVs and evaluate them.");sim.add_argument("--out",default="work/synthetic");sim.add_argument("--seed",type=int,default=17)
    ev=sub.add_parser("evaluate",help="Evaluate CSV file(s) or a directory of trials.");ev.add_argument("--input",required=True);ev.add_argument("--out",default="outputs/pdr_eval");ev.add_argument("--data-source",choices=["real_iphone","synthetic","unknown"],default="unknown");ev.add_argument("--height-cm",type=float,default=HEIGHT_CM_DEFAULT);ev.add_argument("--phone-posture",default=POSTURE_DEFAULT);ev.add_argument("--acc-unit",choices=["m/s2","g"],default="m/s2");ev.add_argument("--k",type=float,default=K_DEFAULT);ev.add_argument("--labels",default=None,help="Sparse reference-event CSV for one input trial; event times are matched to sensor rows.");ev.add_argument("--labels-dir",default=None,help="Directory with one reference CSV per trial, named <sensor-stem>.csv.");ev.add_argument("--train",default=None,help="Optional directory of calibration CSVs with gt_step and gt_step_length_m embedded; kept separate from evaluation trials.")
    args=ap.parse_args()
    if args.cmd=="simulate":
        dest=Path(args.out);generate_synthetic(dest,args.seed);args2=argparse.Namespace(input=str(dest),out=str(dest/"evaluation"),data_source="synthetic",height_cm=165,phone_posture=POSTURE_DEFAULT,acc_unit="m/s2",k=K_DEFAULT)
        inputs=sorted(dest.glob("synthetic_*.csv")); outdir=Path(args2.out);outdir.mkdir(parents=True,exist_ok=True); allrows=[]
        for p in inputs: allrows.extend(process_file(p,outdir,args2))
        if allrows:
            with (outdir/"summary_all_methods.csv").open("w",encoding="utf-8-sig",newline="") as f:w=csv.DictWriter(f,fieldnames=list(allrows[0]));w.writeheader();w.writerows(allrows)
        print(f"Generated {len(inputs)} synthetic trials. Outputs: {outdir.resolve()}")
        print("These synthetic results are not evidence of iPhone 17 performance.")
    else:
        ip=Path(args.input); inputs=sorted(ip.glob("*.csv")) if ip.is_dir() else [ip]
        if args.train:
            train_files=sorted(Path(args.train).glob("*.csv"))
            eval_ip=Path(args.input)
            eval_files=sorted(eval_ip.glob("*.csv")) if eval_ip.is_dir() else [eval_ip]
            overlap={p.resolve() for p in train_files}&{p.resolve() for p in eval_files}
            if overlap: raise SystemExit("Calibration and evaluation files overlap. Use separate whole-trial folders to prevent leakage.")
            model=fit_stride_model(train_files,args.acc_unit)
            if model: print("Calibration-only linear stride model coefficients:",model)
            else: print("Not enough labeled calibration steps; E uses fixed-K Weinberg stride length.")
        else:model=None
        outdir=Path(args.out);outdir.mkdir(parents=True,exist_ok=True); allrows=[]
        for p in inputs:
            if p.name.endswith("_metrics.csv"):continue
            allrows.extend(process_file(p,outdir,args,model))
        if allrows:
            with (outdir/"summary_all_methods.csv").open("w",encoding="utf-8-sig",newline="") as f:w=csv.DictWriter(f,fieldnames=list(allrows[0]));w.writeheader();w.writerows(allrows)
        print(f"Evaluated {len(inputs)} CSV trial(s). Outputs: {outdir.resolve()}")
        print(f"Data source label: {args.data_source}; height={args.height_cm:g} cm; posture={args.phone_posture}")
        if args.data_source!="real_iphone":print("No real-iPhone accuracy claim is made.")

if __name__=="__main__": main()

