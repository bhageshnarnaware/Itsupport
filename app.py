"""
AI IT Support Chatbot - Flask Application
Production-ready for Render deployment.
"""

import os
import uuid
import logging
from datetime import datetime
from logging.handlers import RotatingFileHandler

# ── Load .env before anything else ──────────────────────────────────────────
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass  # dotenv is optional; env vars may already be set by Render

from flask import Flask, render_template, request, jsonify, session
from flask_cors import CORS

# ── App setup ────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'fallback-dev-secret-do-not-use-in-prod')
CORS(app)
app.config['JSON_SORT_KEYS'] = False
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024


# ── Logging ───────────────────────────────────────────────────────────────────
def setup_logging():
    log_level = getattr(logging, os.environ.get('LOG_LEVEL', 'INFO').upper(), logging.INFO)
    fmt = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')

    # Stdout — always available on Render
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.setLevel(log_level)
    app.logger.addHandler(sh)

    # Optional file log
    try:
        log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
        os.makedirs(log_dir, exist_ok=True)
        fh = RotatingFileHandler(os.path.join(log_dir, 'chatbot.log'),
                                  maxBytes=10_485_760, backupCount=5)
        fh.setFormatter(fmt)
        fh.setLevel(log_level)
        app.logger.addHandler(fh)
    except Exception:
        pass  # File logging is optional

    app.logger.setLevel(log_level)
    logging.getLogger('werkzeug').setLevel(logging.WARNING)


setup_logging()


# ── Load core components with explicit error logging ─────────────────────────
try:
    from chatbot_engine import ITSupportChatbot
    chatbot = ITSupportChatbot('rules.json')
    app.logger.info(f"✓ Chatbot loaded with {len(chatbot.rules)} rules")
except Exception as e:
    app.logger.critical(f"✗ FAILED to load chatbot engine: {e}", exc_info=True)
    raise SystemExit(f"Cannot start: chatbot engine failed — {e}")

try:
    from database import DatabaseManager
    db = DatabaseManager()
    app.logger.info(f"✓ Database ready at {db.db_path}")
except Exception as e:
    app.logger.critical(f"✗ FAILED to initialise database: {e}", exc_info=True)
    raise SystemExit(f"Cannot start: database failed — {e}")


# ══════════════════════════════════════════════════════════════════════════════
# HEALTH CHECK  (Render pings this to verify the app is alive)
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/health')
def health_check():
    return jsonify({'status': 'ok', 'timestamp': datetime.utcnow().isoformat()}), 200


# ══════════════════════════════════════════════════════════════════════════════
# WEB ROUTES
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/')
def index():
    if 'session_id' not in session:
        session['session_id'] = str(uuid.uuid4())
    return render_template('index.html')


@app.route('/admin')
def admin_dashboard():
    return jsonify({'message': 'Admin Dashboard',
                    'statistics': db.get_ticket_statistics()})


# ══════════════════════════════════════════════════════════════════════════════
# CHAT API
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/chat', methods=['POST'])
def chat():
    try:
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'error': 'No JSON body received'}), 400

        user_message = (data.get('message') or '').strip()
        if not user_message:
            return jsonify({'success': False, 'error': 'message field is required'}), 400

        sid = data.get('session_id') or session.get('session_id') or str(uuid.uuid4())
        app.logger.info(f"chat sid={sid} msg={user_message[:60]!r}")

        result = chatbot.get_response(user_message)

        db.log_chat_message(
            session_id=sid,
            user_message=user_message,
            bot_response=result['response'],
            confidence=result.get('confidence'),
            category=result.get('category'),
            escalation_triggered=result.get('escalation_required', False)
        )

        return jsonify({
            'success': True,
            'response': result['response'],
            'confidence': result.get('confidence', 0),
            'category': result.get('category', 'Unknown'),
            'escalation_required': result.get('escalation_required', False),
            'session_id': sid,
            'timestamp': datetime.utcnow().isoformat()
        })

    except Exception as e:
        app.logger.error(f"chat error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/chat/suggestions', methods=['GET'])
def get_suggestions():
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify({'suggestions': []})
    return jsonify({'suggestions': chatbot.get_suggestions(q), 'query': q})


@app.route('/api/chat/categories', methods=['GET'])
def get_categories():
    cats = chatbot.get_all_categories()
    return jsonify({'categories': cats, 'count': len(cats)})


# ══════════════════════════════════════════════════════════════════════════════
# TICKETS API
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/tickets', methods=['POST'])
def create_ticket():
    try:
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'error': 'No JSON body received'}), 400

        for field in ['name', 'email', 'issue_description']:
            if not (data.get(field) or '').strip():
                label = field.replace('_', ' ').title()
                return jsonify({'success': False, 'error': f'{label} is required'}), 400

        result = db.create_ticket(
            name=data['name'].strip(),
            email=data['email'].strip().lower(),
            issue_description=data['issue_description'].strip(),
            category=data.get('category', 'General'),
            priority=data.get('priority', 'Medium'),
            chat_session_id=data.get('session_id')
        )
        if result.get('success'):
            app.logger.info(f"ticket {result['ticket_number']} created for {data['email']}")
        return jsonify(result)

    except Exception as e:
        app.logger.error(f"create_ticket error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/tickets', methods=['GET'])
def list_tickets():
    tickets = db.get_all_tickets(
        status=request.args.get('status'),
        limit=request.args.get('limit', 50, type=int),
        offset=request.args.get('offset', 0, type=int)
    )
    return jsonify({'success': True, 'count': len(tickets), 'tickets': tickets})


@app.route('/api/tickets/search', methods=['GET'])
def search_tickets():
    q = (request.args.get('q') or '').strip()
    if not q:
        return jsonify({'success': False, 'error': 'Search query is required'}), 400
    tickets = db.search_tickets(q, request.args.get('limit', 20, type=int))
    return jsonify({'success': True, 'query': q, 'count': len(tickets), 'tickets': tickets})


@app.route('/api/tickets/<ticket_number>', methods=['GET'])
def get_ticket(ticket_number):
    ticket = db.get_ticket(ticket_number)
    if ticket:
        return jsonify({'success': True, 'ticket': ticket})
    return jsonify({'success': False, 'error': f'Ticket {ticket_number} not found'}), 404


@app.route('/api/tickets/user/<email>', methods=['GET'])
def get_user_tickets(email):
    tickets = db.get_tickets_by_email(email, request.args.get('limit', 10, type=int))
    return jsonify({'success': True, 'email': email, 'count': len(tickets), 'tickets': tickets})


@app.route('/api/tickets/<ticket_number>/status', methods=['PUT'])
def update_ticket_status(ticket_number):
    try:
        data = request.get_json(silent=True) or {}
        if not data.get('status'):
            return jsonify({'success': False, 'error': 'status is required'}), 400
        return jsonify(db.update_ticket_status(
            ticket_number, data['status'], data.get('resolution_notes')
        ))
    except Exception as e:
        app.logger.error(f"update_ticket_status error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


# ══════════════════════════════════════════════════════════════════════════════
# STATISTICS API
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/statistics', methods=['GET'])
def get_statistics():
    try:
        return jsonify({
            'success': True,
            'statistics': {
                'tickets': db.get_ticket_statistics(),
                'timestamp': datetime.utcnow().isoformat()
            }
        })
    except Exception as e:
        app.logger.error(f"get_statistics error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


# ══════════════════════════════════════════════════════════════════════════════
# SESSIONS API
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/sessions', methods=['POST'])
def start_session():
    try:
        data = request.get_json(silent=True) or {}
        sid = str(uuid.uuid4())
        db.start_chat_session(sid, data.get('user_name'), data.get('user_email'))
        session['session_id'] = sid
        return jsonify({'success': True, 'session_id': sid})
    except Exception as e:
        app.logger.error(f"start_session error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/sessions/<session_id>/end', methods=['POST'])
def end_session(session_id):
    try:
        data = request.get_json(silent=True) or {}
        ok = db.end_chat_session(session_id, data.get('issue_resolved', False))
        return jsonify({'success': ok})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/sessions/<session_id>/history', methods=['GET'])
def get_session_history(session_id):
    try:
        history = db.get_chat_history(session_id)
        return jsonify({'success': True, 'session_id': session_id,
                        'count': len(history), 'history': history})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ══════════════════════════════════════════════════════════════════════════════
# DIALOGFLOW WEBHOOK
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/dialogflow/webhook', methods=['POST'])
def dialogflow_webhook():
    try:
        req = request.get_json(silent=True) or {}
        query_text = req.get('queryResult', {}).get('queryText', '')
        result = chatbot.get_response(query_text)
        return jsonify({
            'fulfillmentText': result['response'],
            'fulfillmentMessages': [{'text': {'text': [result['response']]}}],
            'payload': {
                'confidence': result.get('confidence'),
                'category': result.get('category'),
                'escalation_required': result.get('escalation_required', False)
            }
        })
    except Exception as e:
        app.logger.error(f"dialogflow_webhook error: {e}", exc_info=True)
        return jsonify({'fulfillmentText': 'Sorry, an error occurred.'})


# ══════════════════════════════════════════════════════════════════════════════
# ERROR HANDLERS
# ══════════════════════════════════════════════════════════════════════════════

@app.errorhandler(400)
def bad_request(e):
    return jsonify({'success': False, 'error': 'Bad request'}), 400

@app.errorhandler(404)
def not_found(e):
    return jsonify({'success': False, 'error': 'Endpoint not found'}), 404

@app.errorhandler(405)
def method_not_allowed(e):
    return jsonify({'success': False, 'error': 'Method not allowed'}), 405

@app.errorhandler(500)
def internal_error(e):
    app.logger.error(f"Unhandled 500: {e}", exc_info=True)
    return jsonify({'success': False, 'error': str(e)}), 500


# ══════════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    debug = os.environ.get('FLASK_ENV', 'production') == 'development'
    app.logger.info(f"Starting on port {port}, debug={debug}")
    app.run(host='0.0.0.0', port=port, debug=debug, threaded=True)
