from flask import Flask
from config import Config
from app.models_local import db_local, seed_defaults


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    db_local.init_app(app)

    with app.app_context():
        db_local.create_all()
        seed_defaults()

        # --- Journal de diagnostic (ADDITIF : ne change aucun comportement) ---
        try:
            import os as _os
            import sys as _sys
            from app.models_local import Setting
            from app.services.diag import diag, process_identity, log_file_path
            from app.services.business import get_global_settings

            s = get_global_settings()
            mysql_keys = ("MYSQL_HOST", "MYSQL_PORT", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DB")
            table_keys = {r.key for r in Setting.query.all() if r.key and r.value}
            missing = [k for k in mysql_keys if k not in table_keys]
            pwd_state = "(renseigné)" if s.get("MYSQL_PASSWORD") else "(vide)"
            source = "table Setting" if not missing else "valeurs par défaut"
            diag(
                f"[BOOT] CQ Dashboard démarré | compte : {process_identity()} "
                f"| Python {_sys.version.split()[0]} | cwd : {_os.getcwd()}"
            )
            diag(f"[BOOT] Journal : {log_file_path()}")
            diag(
                f"[BOOT] MySQL cible : {s.get('MYSQL_USER')}@{s.get('MYSQL_HOST')}:"
                f"{s.get('MYSQL_PORT')}/{s.get('MYSQL_DB')} | mot de passe : {pwd_state} "
                f"| source : {source}"
                + (f" | clés absentes de Setting : {', '.join(missing)}" if missing else "")
            )
        except Exception as _diag_err:
            try:
                print(f"[BOOT][diag] journal indisponible : {_diag_err}")
            except Exception:
                pass

    from app.routes.main import main_bp
    from app.routes.admin import admin_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(admin_bp, url_prefix='/admin')

    # Pré-calcul en arrière-plan : les données de tous les onglets machines sont
    # rafraîchies périodiquement, même sans navigateur connecté.
    from app.services.cache import start_background_refresh
    start_background_refresh(app)

    @app.context_processor
    def inject_global_vars():
        from app.models_local import CQTab, CQMachine
        try:
            tabs = CQTab.query.order_by(CQTab.display_order).all()
            machines = CQMachine.query.order_by(CQMachine.display_order).all()
        except Exception:
            tabs, machines = [], []
        return {
            'global_tabs': tabs,
            'global_machines': machines,
            'app_title': 'CQ Dashboard - IUCT Oncopole'  # Titre fixe
        }

    return app
