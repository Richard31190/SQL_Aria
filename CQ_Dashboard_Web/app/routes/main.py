# -*- coding: utf-8 -*-
# *** routes/main.py ***

# ==============================================================================
# COMMANDES DE COMPILATION PYINSTALLER (PowerShell) :
#
# Emplacement du projet : C:\Users\boisseron\source\repos\SQL Aria\CQ_Dashboard_Web
#
# 1. Ouvrir PowerShell et se placer dans le dossier du projet :
# cd "C:\Users\boisseron\source\repos\SQL Aria\CQ_Dashboard_Web"
#
# 2. Nettoyage des anciens fichiers de build :
# Remove-Item -Recurse -Force build, dist, *.spec -ErrorAction SilentlyContinue
#
# 3. Compilation sur une seule ligne :
# pyinstaller --noconfirm --clean --onedir --console --name "CQ_Dashboard" --hidden-import=flask_sqlalchemy --hidden-import=sqlalchemy --hidden-import=sqlalchemy.dialects.sqlite --hidden-import=mysql.connector --hidden-import=pydicom --hidden-import=dotenv --collect-all flask_sqlalchemy --collect-all sqlalchemy --collect-all pydicom --add-data "app/templates;app/templates" --add-data "app/static;app/static" run.py
# ==============================================================================
import os
from flask import Blueprint, render_template, jsonify, request
from app.models_local import CQTab, CQMachine, Setting, ScanCache
from app.services.business import (
    perform_network_scan,
    get_configured_extensions,
    get_db_last_update_time,  # <--- Ajouté ici
)
from app.services import cache as dashboard_cache

GLOBAL_KEYS = [
    "ADMIN_PASSWORD",
    "LOOKBACK_DAYS",
    "SCAN_DEPTH",
    "SCANDIDOS_SIGNATURE",
    "YEAR_OVERLAP_DAYS",
    "CACHE_REFRESH_SECONDS",
]

main_bp = Blueprint("main", __name__)

@main_bp.route("/")
def index():
    tabs = CQTab.query.order_by(CQTab.display_order).all()
    default_tab = tabs[0].label if tabs else ""
    configured_extensions = get_configured_extensions()

    # Aucune requête lourde ici : les données sont pré-calculées en arrière-plan
    # (app/services/cache.py) et servies instantanément par /api/data.
    return render_template(
        "dashboard.html",
        tabs=[t.to_dict() for t in tabs],
        default_tab=default_tab,
        configured_extensions=configured_extensions,
        machine_schedule=[],
        next_cq_slot=None,
    )

@main_bp.route("/api/data")
def get_data():
    tab_name = request.args.get("tab") or request.args.get("tab_id")
    force = request.args.get("force", "").lower() in ("1", "true", "yes")

    # Lecture instantanée du cache pré-calculé en arrière-plan.
    # ?force=1 recalcule l'onglet demandé immédiatement (boutons ARIA / Scan réseau).
    snap = dashboard_cache.get_data(tab_name, force=force)
    data = snap.get("data") or {}

    db_last_update = snap.get("db_last_update")
    if db_last_update is None:
        # Repli : si le cache n'a jamais pu joindre MySQL, tenter une lecture directe
        db_last_update = get_db_last_update_time()

    return jsonify(
        {
            "status": "success",
            "timestamp": request.args.get("_t"),
            "phantom": data.get("phantom", ""),
            "db_last_update": db_last_update,
            "main_rows": data.get("main_rows", []),
            "prep_rows": data.get("prep_rows", []),
            "counts": data.get("counts", {}),
            "configured_extensions": data.get("configured_extensions", []),
            "scan_interval_min": data.get("scan_interval_min", 3),
            "next_cq_slots": data.get("next_cq_slots"),
            "machine_schedule": data.get("machine_schedule", []),
            "cache_age_sec": snap.get("cache_age_sec"),
            "cache_refreshed_at": snap.get("cache_refreshed_at"),
            "cache_error": snap.get("cache_error"),
        }
    )

@main_bp.route("/api/scan", methods=["POST"])
def trigger_scan():
    try:
        found = perform_network_scan()
        # Recalcul immédiat (non bloquant) du cache de tous les onglets après le scan
        try:
            import threading
            from flask import current_app as _current_app
            _app = _current_app._get_current_object()

            def _refresh_after_scan():
                try:
                    dashboard_cache.refresh_all(app=_app)
                except Exception as _e:
                    print(f"[Cache] Rafraîchissement après scan KO : {_e}")

            threading.Thread(target=_refresh_after_scan, daemon=True, name="cq-cache-after-scan").start()
        except Exception as _e:
            print(f"[Cache] Impossible de lancer le recalcul après scan : {_e}")
        return jsonify({"status": "success", "found_new": found})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@main_bp.route("/api/dicom")
def get_dicom_info():
    """Dump DICOM complet avec priorité au fichier RTPLAN et support multi-fichiers."""
    ipp = request.args.get("ipp")
    target_path = request.args.get("path")

    if not ipp and not target_path:
        return jsonify({"error": "IPP ou chemin de fichier manquant"}), 400

    import pydicom
    from pydicom.datadict import keyword_for_tag, dictionary_description
    from pydicom.sequence import Sequence
    from pydicom.dataelem import DataElement

    # 1. Lister tous les fichiers DICOM du patient (en contournant MAX_PATH)
    from app.services.business import win_long_path, _clean_ipp

    def _usable(p):
        """Chemin réellement utilisable : teste aussi la forme longue Windows."""
        if not p:
            return None
        if os.path.exists(p):
            return p
        alt = win_long_path(p)
        if alt != p and os.path.exists(alt):
            return alt
        return None

    available_scans = []
    matched_rows = []
    if ipp:
        ipp_c = (ipp or "").strip()
        cands = {ipp_c, ipp_c.lstrip("0") or ipp_c, _clean_ipp(ipp_c) or ipp_c}
        like_p = f"%{ipp_c.lstrip('0') or ipp_c}%"
        scans = ScanCache.query.filter(
            ScanCache.file_type == ".dcm",
            (ScanCache.patient_id.in_(list(cands))) | (ScanCache.patient_id.like(like_p))
        ).all()
        matched_rows = scans

        for s in scans:
            usable = _usable(s.file_path)
            if usable:
                available_scans.append({
                    "path": usable,
                    "name": os.path.basename(s.file_path)
                })

    if not available_scans and not target_path:
        if matched_rows:
            # Des fichiers SONT indexés mais aucun n'est lisible : le dire clairement
            # (droits, session réseau ou chemin > 260 caractères).
            ex = matched_rows[0].file_path or "?"
            return jsonify({
                "error": (
                    f"{len(matched_rows)} fichier(s) DICOM sont indexés pour ce patient "
                    f"mais INACCESSIBLES depuis le serveur (droits, session réseau ou "
                    f"chemin trop long). Exemple : {ex}"
                )
            }), 404
        return jsonify({"error": "Aucun fichier DICOM introuvable sur le réseau pour ce patient"}), 404

    # 2. Sélectionner le fichier : Priorité absolue au RTPLAN (fichiers commencant par RP ou de modalité RTPLAN)
    selected_path = target_path

    if not selected_path and available_scans:
        # Chercher un fichier RP... (RT Plan)
        rp_file = next((s["path"] for s in available_scans if os.path.basename(s["path"]).upper().startswith("RP")), None)
        if rp_file:
            selected_path = rp_file
        else:
            # Sinon tester la modalité dans l'en-tête
            for s in available_scans:
                try:
                    hdr = pydicom.dcmread(s["path"], stop_before_pixels=True, specific_tags=['Modality'])
                    if str(getattr(hdr, 'Modality', '')).upper() == 'RTPLAN':
                        selected_path = s["path"]
                        break
                except Exception:
                    pass
            # Sinon prendre le premier disponible
            if not selected_path:
                selected_path = available_scans[0]["path"]

    if not selected_path:
        return jsonify({"error": "Fichier DICOM sélectionné introuvable"}), 404
    usable_sel = _usable(selected_path)
    if usable_sel:
        selected_path = usable_sel
    else:
        return jsonify({"error": f"Fichier DICOM sélectionné introuvable : {selected_path}"}), 404

    try:
        ds = pydicom.dcmread(selected_path, stop_before_pixels=True, force=True)

        def _tag_str(tag) -> str:
            try:
                return f"({int(tag.group):04X},{int(tag.element):04X})"
            except Exception:
                return str(tag)

        def _keyword(tag) -> str:
            try:
                kw = keyword_for_tag(tag)
                if kw: return kw
            except Exception: pass
            try:
                desc = dictionary_description(tag)
                if desc: return desc
            except Exception: pass
            return "Private" if getattr(tag, "is_private", False) else "Unknown"

        def _fmt_value(val, max_len: int = 500):
            if val is None: return ""
            if isinstance(val, (bytes, bytearray)):
                return f"<binary {len(val)} bytes>"
            if isinstance(val, pydicom.valuerep.PersonName):
                return str(val).replace("^", " ")
            if isinstance(val, (list, pydicom.multival.MultiValue)):
                parts = [f"<binary {len(v)} bytes>" if isinstance(v, (bytes, bytearray)) else str(v) for v in val]
                s = " \\ ".join(parts)
            else:
                s = str(val)
            s = s.replace("\x00", "").strip()
            return s[:max_len] + f" … (+{len(s) - max_len} car.)" if len(s) > max_len else s

        def _walk_dataset(dataset, path_prefix: str = "") -> list:
            rows = []
            try:
                elements = list(dataset)
            except Exception:
                return rows

            for elem in elements:
                if not isinstance(elem, DataElement):
                    continue

                tag = elem.tag
                try:
                    if int(tag.group) == 0x7FE0: continue
                except Exception: pass

                tag_s = _tag_str(tag)
                kw = _keyword(tag)
                vr = str(elem.VR) if elem.VR else ""
                name_path = f"{path_prefix}{kw}" if path_prefix else kw

                if vr == "SQ" or isinstance(elem.value, Sequence):
                    seq = elem.value if isinstance(elem.value, Sequence) else []
                    n = len(seq) if seq is not None else 0
                    rows.append({
                        "tag": tag_s, "keyword": kw, "path": name_path, "vr": "SQ",
                        "value": f"<Sequence of {n} item(s)>", "is_seq": True,
                        "depth": path_prefix.count(" › ")
                    })
                    if seq:
                        for i, item in enumerate(seq):
                            item_path = f"{name_path}[{i}] › "
                            rows.append({
                                "tag": tag_s, "keyword": f"Item {i}", "path": f"{name_path}[{i}]",
                                "vr": "ITEM", "value": f"— item #{i} —", "is_seq": True,
                                "depth": path_prefix.count(" › ") + 1
                            })
                            rows.extend(_walk_dataset(item, item_path))
                else:
                    rows.append({
                        "tag": tag_s, "keyword": kw, "path": name_path, "vr": vr,
                        "value": _fmt_value(elem.value), "is_seq": False,
                        "depth": path_prefix.count(" › ")
                    })
            return rows

        elements = _walk_dataset(ds)
        meta_rows = _walk_dataset(ds.file_meta, "FileMeta › ") if hasattr(ds, "file_meta") and ds.file_meta else []

        # Recherche directe de l'énergie pour rassurer l'utilisateur
        detected_energy = None
        for r in elements:
            if r.get("keyword") == "NominalBeamEnergy" or "(300A,0114)" in r.get("tag", ""):
                detected_energy = r.get("value")
                break

        return jsonify({
            "status": "success",
            "file_name": os.path.basename(selected_path),
            "file_path": selected_path,
            "modality": str(getattr(ds, "Modality", "") or ""),
            "sop_class": str(getattr(ds, "SOPClassUID", "") or ""),
            "n_elements": len(elements) + len(meta_rows),
            "detected_energy": detected_energy,
            "available_files": available_scans,
            "file_meta": meta_rows,
            "elements": elements,
        })
    except Exception as e:
        return jsonify({"error": f"Erreur de lecture DICOM : {str(e)}"}), 500
