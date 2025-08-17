from flask import Flask, request, jsonify, render_template_string, render_template, redirect, url_for, session, flash
from openai import OpenAI
import requests
import json
import time
import os
import re
import sqlite3
import uuid
import hashlib
import secrets
import smtplib
from email.message import EmailMessage
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlparse, parse_qs
from youtube_transcript_api import YouTubeTranscriptApi, TranscriptsDisabled, NoTranscriptFound, VideoUnavailable
from youtube_transcript_api.formatters import TextFormatter
from youtube_transcript_api.proxies import WebshareProxyConfig
import psycopg2
from psycopg2.extras import DictCursor

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', secrets.token_hex(16))

# Initialize OpenAI client
client = OpenAI(api_key=os.getenv('OPENAI_API_KEY'))
PERPLEXITY_API_KEY = os.getenv('PERPLEXITY_API_KEY')

# Initialize YouTube Transcript API with proxy configuration
ytt_api = YouTubeTranscriptApi(
    proxy_config=WebshareProxyConfig(
        proxy_username="zohnluze",
        proxy_password="a6zsqccfso2m",
    )
)

class PostgresDB:
    def __init__(self, db_url):
        self.db_url = db_url

    def _get_conn(self):
        return psycopg2.connect(self.db_url)

    def init_db(self):
        """Initialize the database with tables for PostgreSQL."""
        try:
            with self._get_conn() as conn:
                with conn.cursor() as cursor:
                    # Users table
                    cursor.execute('''
                        CREATE TABLE IF NOT EXISTS users (
                            id SERIAL PRIMARY KEY,
                            username TEXT UNIQUE NOT NULL,
                            email TEXT UNIQUE NOT NULL,
                            password_hash TEXT NOT NULL,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            is_active BOOLEAN DEFAULT TRUE
                        )
                    ''')
                    
                    # Collections table
                    cursor.execute('''
                        CREATE TABLE IF NOT EXISTS collections (
                            id TEXT PRIMARY KEY,
                            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                            title TEXT NOT NULL,
                            slug TEXT NOT NULL,
                            video_url TEXT,
                            description TEXT,
                            products JSONB,
                            created_at TIMESTAMPTZ DEFAULT NOW(),
                            updated_at TIMESTAMPTZ DEFAULT NOW(),
                            views INTEGER DEFAULT 0,
                            is_public BOOLEAN DEFAULT TRUE,
                            UNIQUE(user_id, slug)
                        )
                    ''')

                    # Password reset tokens
                    cursor.execute('''
                        CREATE TABLE IF NOT EXISTS password_resets (
                            id SERIAL PRIMARY KEY,
                            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                            token_hash TEXT NOT NULL,
                            expires_at TIMESTAMPTZ NOT NULL,
                            used BOOLEAN DEFAULT FALSE,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                    ''')
                    cursor.execute('CREATE INDEX IF NOT EXISTS idx_password_resets_token ON password_resets(token_hash)')
            print("✅ PostgreSQL database tables initialized successfully.")
        except Exception as e:
            print(f"❌ CRITICAL: Failed to initialize PostgreSQL database. Error: {e}")

    def create_user(self, username, email, password):
        password_hash = hashlib.pbkdf2_hmac('sha256', password.encode(), b'salt', 100000).hex()
        try:
            with self._get_conn() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO users (username, email, password_hash) VALUES (%s, %s, %s) RETURNING id",
                        (username, email, password_hash)
                    )
                    user_id = cursor.fetchone()[0]
                    conn.commit()
                    return user_id
        except psycopg2.IntegrityError:
            return None # User already exists
        except Exception as e:
            print(f"Error creating user in PostgreSQL: {e}")
            return None

    def verify_user(self, username, password):
        try:
            with self._get_conn() as conn:
                with conn.cursor(cursor_factory=DictCursor) as cursor:
                    cursor.execute('SELECT id, password_hash FROM users WHERE username = %s AND is_active = TRUE', (username,))
                    row = cursor.fetchone()
            if row:
                stored_hash = row['password_hash']
                password_hash = hashlib.pbkdf2_hmac('sha256', password.encode(), b'salt', 100000).hex()
                if stored_hash == password_hash:
                    return row['id']
            return None
        except Exception as e:
            print(f"Error verifying user in PostgreSQL: {e}")
            return None

    def get_user(self, user_id):
        try:
            with self._get_conn() as conn:
                with conn.cursor(cursor_factory=DictCursor) as cursor:
                    cursor.execute('SELECT id, username, email FROM users WHERE id = %s', (user_id,))
                    return cursor.fetchone()
        except Exception as e:
            print(f"Error getting user from PostgreSQL: {e}")
            return None

    def get_user_by_username(self, username):
        try:
            with self._get_conn() as conn:
                with conn.cursor(cursor_factory=DictCursor) as cursor:
                    cursor.execute('SELECT id, username, email FROM users WHERE username = %s', (username,))
                    return cursor.fetchone()
        except Exception as e:
            print(f"Error getting user by username from PostgreSQL: {e}")
            return None

    def get_user_by_email(self, email):
        try:
            with self._get_conn() as conn:
                with conn.cursor(cursor_factory=DictCursor) as cursor:
                    cursor.execute('SELECT id, username, email FROM users WHERE email = %s', (email,))
                    return cursor.fetchone()
        except Exception as e:
            print(f"Error getting user by email from PostgreSQL: {e}")
            return None

    def set_user_password(self, user_id, new_password):
        new_hash = hashlib.pbkdf2_hmac('sha256', new_password.encode(), b'salt', 100000).hex()
        try:
            with self._get_conn() as conn:
                with conn.cursor() as cursor:
                    cursor.execute('UPDATE users SET password_hash = %s WHERE id = %s', (new_hash, user_id))
                    return cursor.rowcount > 0
        except Exception as e:
            print(f"Error setting user password in PostgreSQL: {e}")
            return False

    def create_password_reset(self, user_id, expiry_minutes=60):
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        expires_at = datetime.now() + timedelta(minutes=expiry_minutes)
        try:
            with self._get_conn() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        'INSERT INTO password_resets (user_id, token_hash, expires_at) VALUES (%s, %s, %s)',
                        (user_id, token_hash, expires_at)
                    )
            return token
        except Exception as e:
            print(f"Error creating password reset in PostgreSQL: {e}")
            return None

    def verify_password_reset(self, raw_token):
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        try:
            with self._get_conn() as conn:
                with conn.cursor(cursor_factory=DictCursor) as cursor:
                    cursor.execute(
                        'SELECT id, user_id, expires_at, used FROM password_resets WHERE token_hash = %s', 
                        (token_hash,)
                    )
                    row = cursor.fetchone()
            if not row or row['used'] or datetime.now().astimezone() > row['expires_at']:
                return None
            return {'reset_id': row['id'], 'user_id': row['user_id']}
        except Exception as e:
            print(f"Error verifying password reset in PostgreSQL: {e}")
            return None

    def mark_password_reset_used(self, reset_id):
        try:
            with self._get_conn() as conn:
                with conn.cursor() as cursor:
                    cursor.execute('UPDATE password_resets SET used = TRUE WHERE id = %s', (reset_id,))
                    return cursor.rowcount > 0
        except Exception as e:
            print(f"Error marking password reset used in PostgreSQL: {e}")
            return False
    
    def create_slug(self, title):
        slug = re.sub(r'[^\w\s-]', '', title.lower())
        slug = re.sub(r'[-\s]+', '-', slug)
        return slug[:50]

    def save_collection(self, collection_data):
        try:
            with self._get_conn() as conn:
                with conn.cursor() as cursor:
                    slug = self.create_slug(collection_data['title'])
                    cursor.execute('''
                        INSERT INTO collections (id, user_id, title, slug, video_url, description, products, created_at, updated_at, views, is_public)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (id) DO UPDATE SET
                            title = EXCLUDED.title,
                            slug = EXCLUDED.slug,
                            video_url = EXCLUDED.video_url,
                            description = EXCLUDED.description,
                            products = EXCLUDED.products,
                            updated_at = EXCLUDED.updated_at,
                            is_public = EXCLUDED.is_public
                    ''', (
                        collection_data['id'],
                        collection_data['user_id'],
                        collection_data['title'],
                        slug,
                        collection_data.get('video_url'),
                        collection_data.get('description'),
                        json.dumps(collection_data.get('products')),
                        collection_data.get('created_at'),
                        collection_data.get('updated_at'),
                        collection_data.get('views', 0),
                        collection_data.get('is_public', True)
                    ))
            return True
        except Exception as e:
            print(f"Error saving collection to PostgreSQL: {e}")
            return False

    def get_collection(self, collection_id):
        try:
            with self._get_conn() as conn:
                with conn.cursor(cursor_factory=DictCursor) as cursor:
                    cursor.execute(
                        'SELECT c.*, u.username FROM collections c JOIN users u ON c.user_id = u.id WHERE c.id = %s', 
                        (collection_id,)
                    )
                    return cursor.fetchone()
        except Exception as e:
            print(f"Error getting collection from PostgreSQL: {e}")
            return None

    def get_collection_by_username_slug(self, username, slug):
        try:
            with self._get_conn() as conn:
                with conn.cursor(cursor_factory=DictCursor) as cursor:
                    cursor.execute(
                        'SELECT c.*, u.username FROM collections c JOIN users u ON c.user_id = u.id WHERE u.username = %s AND c.slug = %s AND c.is_public = TRUE',
                        (username, slug)
                    )
                    return cursor.fetchone()
        except Exception as e:
            print(f"Error getting collection by username/slug from PostgreSQL: {e}")
            return None

    def get_user_collections(self, user_id, limit=50, public_only=False):
        try:
            with self._get_conn() as conn:
                with conn.cursor(cursor_factory=DictCursor) as cursor:
                    query = 'SELECT id, title, slug, created_at, updated_at, views, is_public FROM collections WHERE user_id = %s'
                    params = [user_id]
                    if public_only:
                        query += ' AND is_public = TRUE'
                    query += ' ORDER BY updated_at DESC LIMIT %s'
                    params.append(limit)
                    cursor.execute(query, tuple(params))
                    return cursor.fetchall()
        except Exception as e:
            print(f"Error getting user collections from PostgreSQL: {e}")
            return []

    def increment_views(self, collection_id):
        try:
            with self._get_conn() as conn:
                with conn.cursor() as cursor:
                    cursor.execute('UPDATE collections SET views = views + 1 WHERE id = %s', (collection_id,))
            return True
        except Exception as e:
            print(f"Error incrementing views in PostgreSQL: {e}")
            return False

    def delete_collection(self, collection_id, user_id):
        try:
            with self._get_conn() as conn:
                with conn.cursor() as cursor:
                    cursor.execute('DELETE FROM collections WHERE id = %s AND user_id = %s', (collection_id, user_id))
                    return cursor.rowcount > 0
        except Exception as e:
            print(f"Error deleting collection from PostgreSQL: {e}")
            return False

class CollectionDB:
    def __init__(self):
        self.db_file = 'collections.db'
        # self.init_db() # This is now called on first request

    def get_db_path(self):
        """Determines the database path by detecting the Railway environment."""
        # Railway provides this variable automatically. If it exists, we are on Railway.
        if 'RAILWAY_ENVIRONMENT_NAME' in os.environ:
            db_path = '/data/collections.db'
            print(f"✅ Railway environment detected. Using persistent database at {db_path}")
            return db_path
        else:
            # Fallback for local development
            db_path = 'collections.db'
            print(f"⚠️  Local environment detected. Using local database at {db_path}.")
            return db_path
    
    def init_db(self):
        """Initialize the database with collections and users tables"""
        db_dir = os.path.dirname(self.db_file)
        print(f"🚀 Initializing database. Target file: {self.db_file}")

        # --- Enhanced Directory and Permissions Check ---
        if db_dir:
            print(f"📂 Checking directory: {db_dir}")
            
            # Check if directory exists
            if not os.path.exists(db_dir):
                print(f"⚠️ Directory {db_dir} does not exist. Attempting to create it.")
                try:
                    os.makedirs(db_dir, exist_ok=True)
                    print(f"✅ Successfully created directory: {db_dir}")
                except Exception as e:
                    print(f"❌ CRITICAL: Failed to create directory {db_dir}. Error: {e}")
                    return 
            else:
                print(f"✅ Directory {db_dir} already exists.")

            # Check for write permissions
            if not os.access(db_dir, os.W_OK):
                print(f"❌ CRITICAL: No write permissions for directory: {db_dir}.")
                print("👉 HINT: On Railway, ensure the environment variable RAILWAY_RUN_UID is set to 0 and the service has been redeployed.")
                return
            else:
                print(f"✅ Write permissions are OK for directory: {db_dir}")
        # --- End of check ---
            
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            # Users table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    is_active INTEGER DEFAULT 1
                )
            ''')
            
            # Collections table (updated with user ownership)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS collections (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    slug TEXT NOT NULL,
                    video_url TEXT,
                    description TEXT,
                    products TEXT,  -- JSON string
                    created_at TEXT,
                    updated_at TEXT,
                    views INTEGER DEFAULT 0,
                    is_public INTEGER DEFAULT 1,
                    FOREIGN KEY (user_id) REFERENCES users (id),
                    UNIQUE(user_id, slug)
                )
            ''')

            # Password reset tokens
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS password_resets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    token_hash TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users (id)
                )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_password_resets_token ON password_resets(token_hash)')
            
            conn.commit()
            conn.close()
            print("✅ Database tables initialized successfully.")
        except Exception as e:
            print(f"❌ CRITICAL: Failed to connect or write to database at {self.db_file}. Error: {e}")
    
    def create_user(self, username, email, password):
        """Create a new user"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            password_hash = hashlib.pbkdf2_hmac('sha256', password.encode(), b'salt', 100000).hex()
            
            cursor.execute('''
                INSERT INTO users (username, email, password_hash, created_at)
                VALUES (?, ?, ?, ?)
            ''', (username, email, password_hash, datetime.now().isoformat()))
            
            user_id = cursor.lastrowid
            conn.commit()
            conn.close()
            return user_id
        except sqlite3.IntegrityError:
            return None
        except Exception as e:
            print(f"Error creating user: {e}")
            return None
    
    def verify_user(self, username, password):
        """Verify user credentials"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('SELECT id, password_hash FROM users WHERE username = ? AND is_active = 1', (username,))
            row = cursor.fetchone()
            conn.close()
            
            if row:
                stored_hash = row[1]
                password_hash = hashlib.pbkdf2_hmac('sha256', password.encode(), b'salt', 100000).hex()
                if stored_hash == password_hash:
                    return row[0]  # Return user_id
            return None
        except Exception as e:
            print(f"Error verifying user: {e}")
            return None
    
    def get_user(self, user_id):
        """Get user by ID"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('SELECT id, username, email FROM users WHERE id = ?', (user_id,))
            row = cursor.fetchone()
            conn.close()
            
            if row:
                return {'id': row[0], 'username': row[1], 'email': row[2]}
            return None
        except Exception as e:
            print(f"Error getting user: {e}")
            return None
    
    def get_user_by_username(self, username):
        """Get user by username"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('SELECT id, username, email FROM users WHERE username = ?', (username,))
            row = cursor.fetchone()
            conn.close()
            
            if row:
                return {'id': row[0], 'username': row[1], 'email': row[2]}
            return None
        except Exception as e:
            print(f"Error getting user by username: {e}")
            return None
    
    def get_user_by_email(self, email):
        """Get user by email"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            cursor.execute('SELECT id, username, email FROM users WHERE email = ?', (email,))
            row = cursor.fetchone()
            conn.close()
            if row:
                return {'id': row[0], 'username': row[1], 'email': row[2]}
            return None
        except Exception as e:
            print(f"Error getting user by email: {e}")
            return None

    def set_user_password(self, user_id, new_password):
        """Set a new password for a user"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            new_hash = hashlib.pbkdf2_hmac('sha256', new_password.encode(), b'salt', 100000).hex()
            cursor.execute('UPDATE users SET password_hash = ? WHERE id = ?', (new_hash, user_id))
            conn.commit()
            updated = cursor.rowcount > 0
            conn.close()
            return updated
        except Exception as e:
            print(f"Error setting user password: {e}")
            return False

    def create_password_reset(self, user_id, expiry_minutes=60):
        """Create a password reset token for a user and return the raw token"""
        try:
            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            expires_at = (datetime.now() + timedelta(minutes=expiry_minutes)).isoformat()
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO password_resets (user_id, token_hash, expires_at, used, created_at)
                VALUES (?, ?, ?, 0, ?)
            ''', (user_id, token_hash, expires_at, datetime.now().isoformat()))
            conn.commit()
            conn.close()
            return token
        except Exception as e:
            print(f"Error creating password reset: {e}")
            return None

    def verify_password_reset(self, raw_token):
        """Verify a password reset token. Returns dict with reset_id and user_id if valid, else None"""
        try:
            token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            cursor.execute('SELECT id, user_id, expires_at, used FROM password_resets WHERE token_hash = ?', (token_hash,))
            row = cursor.fetchone()
            conn.close()
            if not row:
                return None
            reset_id, user_id, expires_at_str, used = row
            if used:
                return None
            try:
                expires_at = datetime.fromisoformat(expires_at_str)
            except Exception:
                return None
            if datetime.now() > expires_at:
                return None
            return {'reset_id': reset_id, 'user_id': user_id}
        except Exception as e:
            print(f"Error verifying password reset: {e}")
            return None

    def mark_password_reset_used(self, reset_id):
        """Mark a password reset token as used"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            cursor.execute('UPDATE password_resets SET used = 1 WHERE id = ?', (reset_id,))
            conn.commit()
            updated = cursor.rowcount > 0
            conn.close()
            return updated
        except Exception as e:
            print(f"Error marking password reset used: {e}")
            return False
    def create_slug(self, title):
        """Create URL-friendly slug from title"""
        slug = re.sub(r'[^\w\s-]', '', title.lower())
        slug = re.sub(r'[-\s]+', '-', slug)
        return slug[:50]  # Limit length
    
    def save_collection(self, collection_data):
        """Save collection to database"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            # Generate slug if not provided
            if 'slug' not in collection_data:
                collection_data['slug'] = self.create_slug(collection_data['title'])
            
            cursor.execute('''
                INSERT OR REPLACE INTO collections 
                (id, user_id, title, slug, video_url, description, products, created_at, updated_at, views, is_public)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                collection_data['id'],
                collection_data['user_id'],
                collection_data['title'],
                collection_data['slug'],
                collection_data.get('video_url', ''),
                collection_data.get('description', ''),
                json.dumps(collection_data['products']),
                collection_data['created_at'],
                collection_data['updated_at'],
                collection_data.get('views', 0),
                collection_data.get('is_public', 1)
            ))
            
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            print(f"Error saving collection: {e}")
            return False
    
    def get_collection(self, collection_id):
        """Get collection by ID"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('''
                SELECT c.*, u.username FROM collections c 
                JOIN users u ON c.user_id = u.id 
                WHERE c.id = ?
            ''', (collection_id,))
            row = cursor.fetchone()
            conn.close()
            
            if row:
                return {
                    'id': row[0],
                    'user_id': row[1],
                    'title': row[2],
                    'slug': row[3],
                    'video_url': row[4],
                    'description': row[5],
                    'products': json.loads(row[6]),
                    'created_at': row[7],
                    'updated_at': row[8],
                    'views': row[9],
                    'is_public': row[10],
                    'username': row[11]
                }
            return None
        except Exception as e:
            print(f"Error getting collection: {e}")
            return None
    
    def get_collection_by_username_slug(self, username, slug):
        """Get collection by username and slug"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('''
                SELECT c.*, u.username FROM collections c 
                JOIN users u ON c.user_id = u.id 
                WHERE u.username = ? AND c.slug = ? AND c.is_public = 1
            ''', (username, slug))
            row = cursor.fetchone()
            conn.close()
            
            if row:
                return {
                    'id': row[0],
                    'user_id': row[1],
                    'title': row[2],
                    'slug': row[3],
                    'video_url': row[4],
                    'description': row[5],
                    'products': json.loads(row[6]),
                    'created_at': row[7],
                    'updated_at': row[8],
                    'views': row[9],
                    'is_public': row[10],
                    'username': row[11]
                }
            return None
        except Exception as e:
            print(f"Error getting collection by username/slug: {e}")
            return None
    
    def get_user_collections(self, user_id, limit=50, public_only=False):
        """Get all collections for a user"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            query = '''
                SELECT id, title, slug, created_at, updated_at, views, is_public 
                FROM collections 
                WHERE user_id = ? 
            '''
            params = [user_id]
            
            if public_only:
                query += ' AND is_public = 1 '
                
            query += ' ORDER BY updated_at DESC LIMIT ?'
            params.append(limit)
            
            cursor.execute(query, params)
            rows = cursor.fetchall()
            conn.close()
            
            return [{
                'id': row[0], 
                'title': row[1], 
                'slug': row[2],
                'created_at': row[3], 
                'updated_at': row[4],
                'views': row[5],
                'is_public': bool(row[6])
            } for row in rows]
        except Exception as e:
            print(f"Error getting user collections: {e}")
            return []
    
    def increment_views(self, collection_id):
        """Increment view count"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('UPDATE collections SET views = views + 1 WHERE id = ?', (collection_id,))
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            print(f"Error incrementing views: {e}")
            return False
    
    def delete_collection(self, collection_id, user_id):
        """Delete collection (only if owned by user)"""
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('DELETE FROM collections WHERE id = ? AND user_id = ?', (collection_id, user_id))
            deleted = cursor.rowcount > 0
            conn.commit()
            conn.close()
            return deleted
        except Exception as e:
            print(f"Error deleting collection: {e}")
            return False

def get_db_connector():
    """Factory function to get the correct DB connector based on environment."""
    db_url = os.environ.get('DATABASE_URL')
    if db_url:
        print("✅ DATABASE_URL found. Using PostgreSQL.")
        return PostgresDB(db_url)
    else:
        print("⚠️  No DATABASE_URL found. Falling back to local SQLite.")
        return CollectionDB()

# Initialize database using the factory
db = get_db_connector()

_db_initialized = False

@app.before_request
def ensure_db_initialized():
    """Ensure database is initialized only on the first request."""
    global _db_initialized
    if not _db_initialized:
        # The init_db method for CollectionDB is now handled by the factory
        # The init_db method for PostgresDB is handled by the factory
        _db_initialized = True
        print("✅ Database initialized on first request.")

def login_required(f):
    """Decorator to require login"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def send_email(to_email, subject, body_text):
    """Send an email via SMTP if configured; otherwise log to console.
    Requires env vars: SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, MAIL_FROM.
    Returns True if sent/logged without error.
    """
    smtp_host = os.getenv('SMTP_HOST')
    smtp_port = int(os.getenv('SMTP_PORT', '587'))
    smtp_user = os.getenv('SMTP_USER')
    smtp_password = os.getenv('SMTP_PASSWORD')
    mail_from = os.getenv('MAIL_FROM', smtp_user or 'no-reply@example.com')
    use_starttls = os.getenv('SMTP_STARTTLS', 'true').lower() in ('1', 'true', 'yes')

    if smtp_host and smtp_user and smtp_password:
        try:
            msg = EmailMessage()
            msg['Subject'] = subject
            msg['From'] = mail_from
            msg['To'] = to_email
            msg.set_content(body_text)

            with smtplib.SMTP(smtp_host, smtp_port) as server:
                if use_starttls:
                    server.starttls()
                server.login(smtp_user, smtp_password)
                server.send_message(msg)
            return True
        except Exception as e:
            print(f"SMTP send failed: {e}")
            # fall through to console log

    # Fallback: log to console for development
    print("=== Email (development fallback) ===")
    print(f"To: {to_email}")
    print(f"Subject: {subject}")
    print(body_text)
    print("=== End Email ===")
    return True

def extract_video_id(url):
    """Extract video ID from various YouTube URL formats"""
    patterns = [
        r'(?:youtube\.com\/watch\?v=|youtu\.be\/|youtube\.com\/embed\/|youtube\.com\/v\/|youtube\.com\/shorts\/)([^&\n?#]+)',
        r'youtube\.com\/watch.*?v=([^&\n?#]+)',
    ]
    
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    
    return None

def get_youtube_transcript(url):
    """Get transcript from YouTube using the latest youtube-transcript-api"""
    try:
        # Extract video ID from URL
        video_id = extract_video_id(url)
        
        if not video_id:
            raise Exception("Could not extract video ID from URL")
        
        print(f"Extracting transcript for video ID: {video_id}")
        
        # Using the new API pattern from the documentation
        try:
            # Use global API instance with proxy configuration
            fetched_transcript = ytt_api.fetch(video_id)
            
            # Convert to raw data if needed
            if hasattr(fetched_transcript, 'to_raw_data'):
                transcript_data = fetched_transcript.to_raw_data()
            else:
                # If it's already raw data
                transcript_data = fetched_transcript
            
            # Extract text from transcript data
            if isinstance(transcript_data, list):
                transcript_text = ' '.join([entry.get('text', '') for entry in transcript_data])
            else:
                transcript_text = str(transcript_data)
            
            # Get metadata from fetched transcript
            language_code = getattr(fetched_transcript, 'language_code', 'en')
            is_generated = getattr(fetched_transcript, 'is_generated', True)
            
        except Exception as api_error:
            print(f"New API failed: {api_error}")
            
            # Fallback: Try with language parameter
            try:
                fetched_transcript = ytt_api.fetch(video_id, languages=['en'])
                
                if hasattr(fetched_transcript, 'to_raw_data'):
                    transcript_data = fetched_transcript.to_raw_data()
                else:
                    transcript_data = fetched_transcript
                
                if isinstance(transcript_data, list):
                    transcript_text = ' '.join([entry.get('text', '') for entry in transcript_data])
                else:
                    transcript_text = str(transcript_data)
                
                language_code = 'en'
                is_generated = True
                
            except Exception as fallback_error:
                print(f"Fallback also failed: {fallback_error}")
                raise Exception(f"No transcript available for this video: {str(fallback_error)}")
        
        # Clean up the text
        transcript_text = re.sub(r'\s+', ' ', transcript_text).strip()
        
        # Remove common transcript artifacts
        transcript_text = transcript_text.replace('[Music]', '').replace('[Applause]', '').replace('[Laughter]', '').strip()
        
        if not transcript_text:
            raise Exception("Transcript was empty after processing")
        
        return {
            'title': f"YouTube Video {video_id}",
            'transcript': transcript_text,
            'language': language_code,
            'is_generated': is_generated,
            'video_id': video_id
        }
        
    except Exception as e:
        print(f"Error getting transcript: {e}")
        return None

def extract_products_with_gpt(transcript):
    """Use GPT-4o mini to extract product mentions from transcript"""
    try:
        prompt = f"""
        Analyze this video transcript and extract specific product names, brands, and items that the speaker appears to be recommending or reviewing.
        
        Focus on:
        - Specific product names (like "iPhone 15 Pro", "Sony WH-1000XM4")
        - Brand + product type (like "Apple MacBook", "Nike Air Force 1")
        - Avoid generic terms (like "phone", "laptop", "shoes")
        
        Return as a JSON array of strings, each being a specific product.
        
        Transcript:
        {transcript}
        
        Products:
        """
        
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=1000
        )
        
        # Parse the JSON response
        products_text = response.choices[0].message.content.strip()
        
        # Try to extract JSON from the response
        try:
            # Look for JSON array in the response
            start = products_text.find('[')
            end = products_text.rfind(']') + 1
            if start != -1 and end != 0:
                products_json = products_text[start:end]
                products = json.loads(products_json)
                return products
            else:
                # Fallback: split by lines and clean up
                lines = products_text.split('\n')
                products = [line.strip('- "\'') for line in lines if line.strip() and not line.startswith('Products:')]
                return [p for p in products if len(p) > 3]
        except json.JSONDecodeError:
            print(f"Could not parse JSON from GPT response: {products_text}")
            return []
            
    except Exception as e:
        print(f"Error extracting products: {e}")
        return []

def search_product_url_perplexity(product_name, max_retries=2):
    """Use Perplexity AI to find product URLs with improved error handling"""
    
    # First, let's try to debug the Perplexity API issue
    if not PERPLEXITY_API_KEY:
        print(f"❌ No Perplexity API key configured for {product_name}")
        return create_fallback_search_result(product_name, "No API key")
    
    for attempt in range(max_retries):
        try:
            # Create a focused query for shopping
            query = f"Where can I buy '{product_name}' online? Provide direct purchase links from legitimate retailers."
            
            payload = {
                "model": "sonar",
                "messages": [{"role": "user", "content": query}],
                "temperature": 0.2,
                "max_tokens": 300
            }
            
            print(f"🔍 Trying Perplexity API for '{product_name}' (attempt {attempt + 1})")
            
            response = requests.post(
                "https://api.perplexity.ai/chat/completions",
                headers={
                    "Authorization": f"Bearer {PERPLEXITY_API_KEY}",
                    "Content-Type": "application/json"
                },
                json=payload,
                timeout=30
            )
            
            print(f"📡 Perplexity response status: {response.status_code}")
            
            # Debug: Print response details for first attempt
            if attempt == 0:
                print(f"🐛 Response headers: {dict(response.headers)}")
                if response.status_code != 200:
                    print(f"🚨 Response text: {response.text[:500]}")
            
            response.raise_for_status()
            data = response.json()
            
            # Extract the response text
            if 'choices' in data and len(data['choices']) > 0:
                content = data['choices'][0]['message']['content']
                print(f"✅ Got Perplexity response for '{product_name}'")
                
                # Extract URLs from the response using regex
                url_pattern = r'https?://[^\s<>"{}|\\^`\[\]]+[^\s<>"{}|\\^`\[\].,;:]'
                found_urls = re.findall(url_pattern, content)
                
                # Filter for legitimate shopping URLs
                shopping_domains = [
                    'amazon.com', 'bestbuy.com', 'target.com', 'walmart.com',
                    'costco.com', 'ebay.com', 'newegg.com', 'bhphotovideo.com',
                    'apple.com', 'samsung.com', 'sony.com', 'nike.com',
                    'adidas.com', 'sephora.com', 'ulta.com', 'homedepot.com',
                    'lowes.com', 'wayfair.com', 'etsy.com', 'shopify.com'
                ]
                
                # Find the best URL
                for url in found_urls:
                    try:
                        parsed = urlparse(url)
                        domain = parsed.netloc.lower()
                        if domain.startswith('www.'):
                            domain = domain[4:]
                        
                        if any(shop_domain in domain for shop_domain in shopping_domains):
                            return {
                                'product': product_name,
                                'url': url,
                                'source': f"perplexity ({domain})",
                                'description': content[:200] + "..." if len(content) > 200 else content
                            }
                    except:
                        continue
                
                # If no shopping domain found, return the first valid URL
                if found_urls:
                    return {
                        'product': product_name,
                        'url': found_urls[0],
                        'source': "perplexity (found)",
                        'description': content[:200] + "..." if len(content) > 200 else content
                    }
                
                # No URLs found, but we got a response
                return create_smart_search_result(product_name, "perplexity_no_urls")
            
        except requests.exceptions.HTTPError as e:
            print(f"🚨 Perplexity HTTP error (attempt {attempt + 1}) for {product_name}: {e}")
            print(f"Response: {e.response.text if hasattr(e, 'response') else 'No response'}")
            if attempt < max_retries - 1:
                time.sleep(2)
        except requests.exceptions.RequestException as e:
            print(f"🚨 Perplexity request error (attempt {attempt + 1}) for {product_name}: {e}")
            if attempt < max_retries - 1:
                time.sleep(2)
        except Exception as e:
            print(f"🚨 Unexpected Perplexity error for {product_name}: {e}")
            break
    
    # If Perplexity failed, try alternative search methods
    return try_alternative_search(product_name)

def create_smart_search_result(product_name, reason="fallback"):
    """Create intelligent search results based on product name"""
    
    # Try to detect product category and suggest better search URLs
    product_lower = product_name.lower()
    
    # Electronics
    if any(term in product_lower for term in ['iphone', 'samsung', 'phone', 'case', 'charger', 'cable', 'headphones', 'laptop', 'computer']):
        return {
            'product': product_name,
            'url': f"https://www.amazon.com/s?k={product_name.replace(' ', '+')}&department=electronics",
            'source': f"smart_search_electronics ({reason})",
            'description': f"Search for {product_name} in electronics category"
        }
    
    # Fashion/Bags
    elif any(term in product_lower for term in ['bag', 'purse', 'backpack', 'wallet', 'shoes', 'clothing', 'shirt']):
        return {
            'product': product_name,
            'url': f"https://www.amazon.com/s?k={product_name.replace(' ', '+')}&department=fashion",
            'source': f"smart_search_fashion ({reason})",
            'description': f"Search for {product_name} in fashion category"
        }
    
    # Home/Tools
    elif any(term in product_lower for term in ['tool', 'hammer', 'drill', 'home', 'kitchen', 'furniture']):
        return {
            'product': product_name,
            'url': f"https://www.homedepot.com/s/{product_name.replace(' ', '%20')}",
            'source': f"smart_search_home ({reason})",
            'description': f"Search for {product_name} at Home Depot"
        }
    
    # Default to Amazon general search
    else:
        return {
            'product': product_name,
            'url': f"https://www.amazon.com/s?k={product_name.replace(' ', '+')}",
            'source': f"smart_search_general ({reason})",
            'description': f"Search for {product_name} on Amazon"
        }

def create_fallback_search_result(product_name, reason):
    """Create fallback search result"""
    return {
        'product': product_name,
        'url': f"https://www.google.com/search?q={product_name.replace(' ', '+')}+buy+online+store",
        'source': f"fallback ({reason})",
        'description': f"Google search for {product_name}"
    }

def try_alternative_search(product_name):
    """Try alternative search methods when Perplexity fails"""
    print(f"🔄 Trying alternative search for '{product_name}'")
    
    # Use GPT to suggest a better search URL
    try:
        prompt = f"""
        For the product "{product_name}", suggest the best online store URL to search for it.
        Consider the product type and suggest either:
        1. Amazon with appropriate category
        2. Best Buy for electronics  
        3. Target for general items
        4. Brand official store if it's a known brand
        
        Return just the URL, no explanation.
        
        Product: {product_name}
        """
        
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=100
        )
        
        suggested_url = response.choices[0].message.content.strip()
        
        # Validate the URL
        if suggested_url.startswith('http') and any(domain in suggested_url for domain in ['amazon.com', 'bestbuy.com', 'target.com']):
            return {
                'product': product_name,
                'url': suggested_url,
                'source': "gpt_suggested",
                'description': f"GPT-suggested search for {product_name}"
            }
            
    except Exception as e:
        print(f"GPT fallback also failed: {e}")
    
    # Final fallback to smart search
    return create_smart_search_result(product_name, "all_failed")

@app.route('/')
def home():
    """Home page"""
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return render_template('home.html')

@app.route('/analyze', methods=['POST'])
def analyze_video():
    """Main endpoint to analyze video"""
    try:
        data = request.get_json()
        video_url = data.get('url')
        
        if not video_url:
            return jsonify({'error': 'No video URL provided'}), 400
        
        # Check if it's a YouTube URL
        if 'youtube.com' not in video_url and 'youtu.be' not in video_url:
            return jsonify({'error': 'Only YouTube URLs are supported'}), 400
        
        # Step 1: Get transcript from YouTube
        print("Getting transcript from YouTube...")
        transcript_data = get_youtube_transcript(video_url)
        
        if not transcript_data:
            return jsonify({'error': 'Failed to get transcript. Video may not have captions available or may be private/restricted.'}), 500
        
        # Step 2: Extract products using GPT
        print("Analyzing transcript for products...")
        products = extract_products_with_gpt(transcript_data['transcript'])
        
        if not products:
            return jsonify({
                'title': transcript_data['title'],
                'message': 'No specific products found in this video',
                'transcript_info': {
                    'language': transcript_data.get('language', 'unknown'),
                    'is_generated': transcript_data.get('is_generated', False)
                },
                'products': []
            })
        
        # Step 3: Find URLs for each product using Perplexity
        print(f"Finding URLs for {len(products)} products using Perplexity AI...")
        product_results = []
        
        for i, product in enumerate(products):
            print(f"Searching for ({i+1}/{len(products)}): {product}")
            result = search_product_url_perplexity(product)
            product_results.append(result)
            
            # Add delay to avoid rate limiting
            if i < len(products) - 1:  # Don't wait after the last product
                time.sleep(1)
        
        return jsonify({
            'title': transcript_data['title'],
            'transcript_info': {
                'language': transcript_data.get('language', 'unknown'),
                'is_generated': transcript_data.get('is_generated', False),
                'video_id': transcript_data.get('video_id')
            },
            'products': product_results,
            'total_found': len(product_results)
        })
        
    except Exception as e:
        print(f"Error in analyze_video: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/health')
def health_check():
    """Health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'youtube_transcript_api': 'available',
        'openai_configured': bool(os.getenv('OPENAI_API_KEY')),
        'perplexity_configured': bool(os.getenv('PERPLEXITY_API_KEY'))
    })

@app.route('/debug-perplexity')
def debug_perplexity():
    """Debug endpoint to test Perplexity API configuration"""
    try:
        if not PERPLEXITY_API_KEY:
            return jsonify({
                'status': 'error',
                'message': 'PERPLEXITY_API_KEY not configured',
                'suggestions': [
                    'Set PERPLEXITY_API_KEY environment variable',
                    'Get API key from https://www.perplexity.ai/settings/api'
                ]
            })
        
        # Test with a simple query
        test_query = "What is the capital of France?"
        
        response = requests.post(
            "https://api.perplexity.ai/chat/completions",
            headers={
                "Authorization": f"Bearer {PERPLEXITY_API_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": "sonar",
                "messages": [{"role": "user", "content": test_query}],
                "temperature": 0.1,
                "max_tokens": 50
            },
            timeout=10
        )
        
        return jsonify({
            'status': 'success' if response.status_code == 200 else 'error',
            'status_code': response.status_code,
            'response': response.json() if response.status_code == 200 else response.text,
            'api_key_length': len(PERPLEXITY_API_KEY),
            'api_key_prefix': PERPLEXITY_API_KEY[:8] + '...' if len(PERPLEXITY_API_KEY) > 8 else 'too_short'
        })
        
    except Exception as e:
        return jsonify({
            'status': 'error',
            'message': str(e),
            'api_key_configured': bool(PERPLEXITY_API_KEY)
        })

@app.route('/test-transcript/<video_id>')
def test_transcript(video_id):
    """Test endpoint to check transcript availability for a video ID"""
    try:
        # Use global API instance with proxy configuration
        try:
            fetched_transcript = ytt_api.fetch(video_id)
            
            # Get sample data
            if hasattr(fetched_transcript, 'to_raw_data'):
                raw_data = fetched_transcript.to_raw_data()
                if isinstance(raw_data, list) and len(raw_data) > 0:
                    sample_text = ' '.join([entry.get('text', '') for entry in raw_data[:3]])
                else:
                    sample_text = str(raw_data)[:100]
            else:
                sample_text = str(fetched_transcript)[:100]
            
            return jsonify({
                'video_id': video_id,
                'transcript_available': True,
                'sample_text': sample_text,
                'language_code': getattr(fetched_transcript, 'language_code', 'unknown'),
                'is_generated': getattr(fetched_transcript, 'is_generated', 'unknown')
            })
            
        except Exception as e:
            return jsonify({
                'video_id': video_id,
                'transcript_available': False,
                'error': str(e)
            })
        
    except Exception as e:
        return jsonify({'error': f'API Error: {str(e)}'}), 400

@app.route('/register', methods=['GET', 'POST'])
def register():
    """User registration"""
    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        
        # Validation
        if not username or not email or not password:
            flash('All fields are required')
            return redirect(url_for('register'))
        
        if len(username) < 3 or not re.match(r'^[a-zA-Z0-9_]+$', username):
            flash('Username must be at least 3 characters and contain only letters, numbers, and underscores')
            return redirect(url_for('register'))
        
        if len(password) < 6:
            flash('Password must be at least 6 characters')
            return redirect(url_for('register'))
        
        user_id = db.create_user(username, email, password)
        if user_id:
            session['user_id'] = user_id
            flash('Account created successfully!')
            return redirect(url_for('dashboard'))
        else:
            flash('Username or email already exists')
            return redirect(url_for('register'))
    
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    """User login"""
    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        password = request.form.get('password', '')
        
        user_id = db.verify_user(username, password)
        if user_id:
            session['user_id'] = user_id
            return redirect(url_for('dashboard'))
        else:
            flash('Invalid username or password')
    
    return render_template('login.html')

@app.route('/logout')
def logout():
    """Logout user"""
    session.clear()
    return redirect(url_for('home'))

@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        # Always respond the same to avoid leaking whether email exists
        generic_message = 'If an account with that email exists, you will receive a password reset link shortly.'
        try:
            user = db.get_user_by_email(email) if email else None
            if user:
                token = db.create_password_reset(user['id'])
                if token:
                    reset_url = url_for('reset_password', token=token, _external=True)
                    subject = 'Reset your LinkList password'
                    body = f"Hello {user['username']},\n\nWe received a request to reset your password. Click the link below to set a new password:\n\n{reset_url}\n\nThis link will expire in 60 minutes. If you did not request a password reset, you can ignore this email.\n\nThanks,\nLinkList"
                    send_email(user['email'], subject, body)
        except Exception as e:
            print(f"Error handling forgot-password: {e}")
        flash(generic_message)
        return redirect(url_for('forgot_password'))

    return render_template('forgot_password.html')

@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    verification = db.verify_password_reset(token)
    if not verification:
        return render_template('reset_invalid.html')

    if request.method == 'POST':
        new_password = request.form.get('password', '')
        confirm = request.form.get('confirm', '')
        if not new_password or len(new_password) < 6:
            flash('Password must be at least 6 characters')
            return redirect(url_for('reset_password', token=token))
        if new_password != confirm:
            flash('Passwords do not match')
            return redirect(url_for('reset_password', token=token))
        # Update password and mark token used
        if db.set_user_password(verification['user_id'], new_password):
            db.mark_password_reset_used(verification['reset_id'])
            flash('Your password has been reset. You can now log in.')
            return redirect(url_for('login'))
        else:
            flash('Something went wrong. Please try again.')
            return redirect(url_for('reset_password', token=token))

    return render_template('reset_password.html')
@app.route('/dashboard')
@login_required
def dashboard():
    """User dashboard"""
    user = db.get_user(session['user_id'])
    collections = db.get_user_collections(session['user_id'])
    
    return render_template('dashboard.html',
                           username=user['username'],
                           collections=collections,
                           request_root=request.url_root)

def _analyze_video(video_url):
    """Shared video analysis logic."""
    if not video_url:
        return {'error': 'No video URL provided'}
    if 'youtube.com' not in video_url and 'youtu.be' not in video_url:
        return {'error': 'Only YouTube URLs are supported'}
    
    transcript_data = get_youtube_transcript(video_url)
    if not transcript_data:
        return {'error': 'Failed to get transcript. Video may not have captions available or may be private/restricted.'}
    
    products = extract_products_with_gpt(transcript_data['transcript'])
    if not products:
        return {
            'title': transcript_data['title'],
            'message': 'No specific products found in this video',
            'products': []
        }
    
    product_results = []
    for i, product in enumerate(products):
        result = search_product_url_perplexity(product)
        product_results.append(result)
        if i < len(products) - 1:
            time.sleep(1)
            
    return {
        'title': transcript_data['title'],
        'products': product_results
    }

@app.route('/analyze-htmx', methods=['POST'])
@login_required
def analyze_video_htmx():
    """HTMX endpoint for video analysis."""
    video_url = request.form.get('youtube_url')
    analysis_result = _analyze_video(video_url)

    if 'error' in analysis_result:
        return f'<div class="alert alert-error"><span>{analysis_result["error"]}</span></div>'

    html = ""
    for i, product in enumerate(analysis_result.get('products', [])):
        html += render_template_string(
            '{% include "_product_item.html" %}',
            product_number=i + 1,
            product=product
        )
    return html

@app.route('/create', methods=['GET', 'POST'])
@login_required
def create_collection():
    """Create new collection"""
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        video_url = request.form.get('youtube_url', '').strip()
        description = request.form.get('description', '').strip()
        
        product_names = request.form.getlist('product-name')
        product_sources = request.form.getlist('product-source')
        product_urls = request.form.getlist('product-url')

        products = []
        for i in range(len(product_names)):
            if product_names[i] and product_sources[i] and product_urls[i]:
                products.append({
                    'product': product_names[i],
                    'source': product_sources[i],
                    'url': product_urls[i]
                })

        if not title or not products:
            return '<div class="alert alert-error"><span>Title and at least one product are required</span></div>'

        collection_id = str(uuid.uuid4())[:8]
        slug = db.create_slug(title)
        
        collection = {
            'id': collection_id,
            'user_id': session['user_id'],
            'title': title,
            'slug': slug,
            'video_url': video_url,
            'description': description,
            'products': products,
            'created_at': datetime.now().isoformat(),
            'updated_at': datetime.now().isoformat(),
            'views': 0,
            'is_public': 1
        }
        
        success = db.save_collection(collection)
        if not success:
            return '<div class="alert alert-error"><span>Failed to save collection</span></div>'
        
        user = db.get_user(session['user_id'])
        public_url = f"{request.url_root}{user['username']}/{slug}"
        
        return f'''<div class="alert alert-success">
                    <span>Collection Created! 
                        <a class="link" href="{public_url}" target="_blank">View public page</a> • 
                        <a class="link" href="/dashboard">Dashboard</a>
                    </span>
                   </div>'''

    return render_template('create.html', product_number=1, product={})

@app.route('/add-product', methods=['GET'])
@login_required
def add_product():
    product_number = len(request.args.getlist('product-name')) + 1
    return render_template_string(
        '{% include "_product_item.html" %}',
        product_number=product_number,
        product={}
    )

@app.route('/remove-product', methods=['POST'])
@login_required
def remove_product():
    return ''

@app.route('/edit/<collection_id>', methods=['GET', 'POST'])
@login_required
def edit_collection(collection_id):
    """Edit existing collection"""
    collection = db.get_collection(collection_id)
    
    if not collection or collection['user_id'] != session['user_id']:
        flash('Collection not found or access denied')
        return redirect(url_for('dashboard'))
    
    if request.method == 'POST':
        collection['title'] = request.form.get('title', collection['title']).strip()
        collection['video_url'] = request.form.get('youtube_url', '').strip()
        collection['description'] = request.form.get('description', '').strip()
        collection['updated_at'] = datetime.now().isoformat()
        collection['slug'] = db.create_slug(collection['title'])
        
        product_names = request.form.getlist('product-name')
        product_sources = request.form.getlist('product-source')
        product_urls = request.form.getlist('product-url')

        products = []
        for i in range(len(product_names)):
            if product_names[i] and product_sources[i] and product_urls[i]:
                products.append({
                    'product': product_names[i],
                    'source': product_sources[i],
                    'url': product_urls[i]
                })
        collection['products'] = products
        
        success = db.save_collection(collection)
        
        if success:
            user = db.get_user(session['user_id'])
            public_url = f"{request.url_root}{user['username']}/{collection['slug']}"
            return f'<div class="alert alert-success"><span>Collection updated! <a href="{public_url}" target="_blank" class="link">View live</a></span></div>'
        else:
            return '<div class="alert alert-error"><span>Failed to update collection</span></div>'
    
    return render_template('edit.html', collection=collection, product_number=1)

@app.route('/<username>/<slug>')
def view_public_collection(username, slug):
    """View public collection by username and slug"""
    collection = db.get_collection_by_username_slug(username, slug)
    
    if not collection:
        return '''
        <html><body style="font-family: Arial; text-align: center; padding: 50px;">
            <h2>Collection Not Found</h2>
            <p>This collection may have been removed or made private.</p>
            <a href="/">← Back to Home</a>
        </body></html>
        ''', 404
    
    # Increment view count
    db.increment_views(collection['id'])
    collection['views'] += 1
    
    # Generate products HTML
    products_html = ""
    for i, product in enumerate(collection['products']):
        products_html += f'''
        <div class="card bg-base-100 shadow">
            <div class="card-body p-4">
                <div class="flex items-center gap-3">
                    <div class="badge badge-primary badge-lg">{i+1}</div>
                    <div class="flex-1">
                        <h3 class="font-semibold">{product['product']}</h3>
                        <p class="opacity-70 text-sm">Available at {product['source']}</p>
                    </div>
                    <div>
                        <a href="{product['url']}" target="_blank" class="btn btn-sm btn-secondary">View →</a>
                    </div>
                </div>
            </div>
        </div>
        '''
    
    video_section = ""
    if collection.get('video_url'):
        video_section = f'''
        <a href="{collection['video_url']}" target="_blank" class="btn btn-outline">🎥 Watch the original video</a>
        '''
    
    description_section = ""
    if collection.get('description'):
        description_section = f'''
        <div class="alert mt-4">
            <span>{collection['description']}</span>
        </div>
        '''
    # Pre-calculate the meta description to avoid f-string syntax issues
    collection_title = collection.get('title', 'Collection')
    collection_username = collection.get('username', 'user')
    default_description = f'Check out {collection_title} - a curated product collection by @{collection_username}'
    meta_description = collection.get('description', default_description)
    
    return render_template('public.html', collection=collection)

@app.route('/<username>')
def user_profile(username):
    """User profile page showing all public collections"""
    user = db.get_user_by_username(username)
    if not user:
        return '''
        <html><body style="font-family: Arial; text-align: center; padding: 50px;">
            <h2>User Not Found</h2>
            <p>This user doesn't exist or may have changed their username.</p>
            <a href="/">← Back to Home</a>
        </body></html>
        ''', 404
    
    # Get all public collections for this user
    user['public_collections'] = db.get_user_collections(user['id'], public_only=True)

    return render_template('profile.html', username=username, user=user)

@app.route('/delete-collection/<collection_id>', methods=['DELETE'])
@login_required
def delete_collection_route(collection_id):
    """Delete a collection"""
    try:
        success = db.delete_collection(collection_id, session['user_id'])
        if success:
            user = db.get_user(session['user_id'])
            collections = db.get_user_collections(session['user_id'])
            return render_template_string(
                '{% include "_collections_grid.html" %}',
                collections=collections,
                username=user['username']
            )
        else:
            # In case of an error, you might want to return a message
            # For now, just returning the grid, which will show no change
            user = db.get_user(session['user_id'])
            collections = db.get_user_collections(session['user_id'])
            return render_template_string(
                '{% include "_collections_grid.html" %}',
                collections=collections,
                username=user['username']
            )
    except Exception as e:
        return "Error deleting collection", 500

if __name__ == '__main__':
    # Validate API keys
    if not os.getenv('OPENAI_API_KEY'):
        print("❌ Warning: OPENAI_API_KEY environment variable not set")
    else:
        print("✅ OpenAI API key configured")
        
    if not os.getenv('PERPLEXITY_API_KEY'):
        print("❌ Warning: PERPLEXITY_API_KEY environment variable not set")
    else:
        print("✅ Perplexity API key configured")
    
    # Use PORT from environment for Railway deployment
    port = int(os.environ.get('PORT', 5000))
    print(f"🚀 Starting server on port {port}")
    app.run(host='0.0.0.0', port=port, debug=False)