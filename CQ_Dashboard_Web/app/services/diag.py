# -*- coding: utf-8 -*-
"""
Journal de diagnostic CQ Dashboard — module ADDITIF.

Objectif : rendre visibles les deux pannes silencieuses de la mise en
production (service Windows) :
  1) le scan des dossiers réseau protégés (droits partage + NTFS) ;
  2) la connexion MySQL (miroir ARIA) et la source des identifiants.

Ce module n'altère AUCUN comportement applicatif : il écrit des lignes
de journal sur la console ET dans instance/diagnostic.log, sans jamais
lever d'exception (tout est protégé par try/except).

Emplacement du fichier journal :
  - défaut : <dossier du projet>/instance/diagnostic.log
  - surcharge possible : variable d'environnement CQ_DIAG_LOG
    (utile si le dossier instance n'est pas accessible en écriture).
"""
import os
import datetime

try:
    import getpass as _getpass
except Exception:  # pragma: no cover
    _getpass = None

# <projet>/app/services/diag.py -> <projet>
_BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LOG_FILE = os.environ.get("CQ_DIAG_LOG") or os.path.join(_BASE_DIR, "instance", "diagnostic.log")


def process_identity() -> str:
    """Identité Windows du process (ex: 'NT AUTHORITY\\SYSTEM' ou 'DOMAINE\\user')."""
    try:
        user = _getpass.getuser() if _getpass else ""
    except Exception:
        user = ""
    if not user:
        user = os.environ.get("USERNAME", "?")
    domain = os.environ.get("USERDOMAIN", "")
    return f"{domain}\\{user}" if domain else user


def diag(message: str) -> None:
    """Écrit une ligne horodatée sur la console et dans le fichier journal.
    Ne lève JAMAIS d'exception."""
    try:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[DIAG {stamp}] {message}"
    except Exception:
        return
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        log_dir = os.path.dirname(_LOG_FILE)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        with open(_LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def log_file_path() -> str:
    """Chemin du fichier journal (pour l'afficher au démarrage)."""
    return _LOG_FILE
