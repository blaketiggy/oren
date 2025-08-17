from flask import Flask, request, jsonify
from openai import OpenAI
import requests
import json
import time
import os
import re
from urllib.parse import urlparse, parse_qs
from youtube_transcript_api import YouTubeTranscriptApi, TranscriptsDisabled, NoTranscriptFound, VideoUnavailable
from youtube_transcript_api.formatters import TextFormatter
from youtube_transcript_api.proxies import WebshareProxyConfig

app = Flask(__name__)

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
def index():
    """Simple HTML interface"""
    return '''
    <!DOCTYPE html>
    <html>
    <head>
        <title>Video Product Finder</title>
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <style>
            * {
                box-sizing: border-box;
                margin: 0;
                padding: 0;
            }
            
            body { 
                font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; 
                max-width: 800px; 
                margin: 0 auto; 
                padding: 20px; 
                background-color: #f5f5f5;
                line-height: 1.6;
            }
            
            .container {
                background: white;
                border-radius: 12px;
                padding: 30px;
                box-shadow: 0 2px 10px rgba(0,0,0,0.1);
                margin: 20px 0;
            }
            
            h1 { 
                color: #333;
                font-size: 2rem;
                margin-bottom: 20px;
                text-align: center;
            }
            
            input { 
                width: 100%; 
                padding: 15px; 
                margin: 15px 0; 
                border: 2px solid #e0e0e0;
                border-radius: 8px;
                font-size: 16px;
                transition: border-color 0.3s ease;
            }
            
            input:focus {
                outline: none;
                border-color: #007cba;
                box-shadow: 0 0 0 3px rgba(0, 124, 186, 0.1);
            }
            
            button { 
                background: #007cba; 
                color: white; 
                padding: 15px 30px; 
                border: none; 
                border-radius: 8px; 
                cursor: pointer; 
                font-size: 16px;
                font-weight: 600;
                width: 100%;
                transition: background-color 0.3s ease;
            }
            
            button:hover { 
                background: #005a8a; 
            }
            
            button:disabled { 
                background: #ccc; 
                cursor: not-allowed; 
            }
            
            .result { 
                background: #f8f9fa; 
                padding: 20px; 
                margin: 15px 0; 
                border-radius: 8px;
                border-left: 4px solid #007cba;
            }
            
            .info { 
                background: #e3f2fd; 
                padding: 20px; 
                margin: 15px 0; 
                border-radius: 8px; 
                color: #1976d2;
                border-left: 4px solid #1976d2;
            }
            
            .error { 
                background: #ffebee; 
                padding: 20px; 
                margin: 15px 0; 
                border-radius: 8px; 
                color: #c62828;
                border-left: 4px solid #c62828;
            }
            
            .loading { 
                text-align: center; 
                padding: 30px; 
                font-size: 18px;
                color: #666;
            }
            
            .product-link {
                display: inline-block;
                background: #007cba;
                color: white;
                text-decoration: none;
                padding: 8px 16px;
                border-radius: 6px;
                margin: 10px 0;
                font-weight: 500;
                transition: background-color 0.3s ease;
            }
            
            .product-link:hover {
                background: #005a8a;
            }
            
            .product-source {
                color: #666;
                font-size: 14px;
                margin-top: 8px;
            }
            
            .video-title {
                font-size: 1.5rem;
                color: #333;
                margin-bottom: 15px;
                word-wrap: break-word;
            }
            
            .transcript-info {
                background: #f0f8ff;
                padding: 15px;
                border-radius: 6px;
                margin: 15px 0;
                font-size: 14px;
                color: #555;
            }
            
            .products-count {
                font-size: 1.2rem;
                color: #333;
                margin: 20px 0 15px 0;
                font-weight: 600;
            }
            
            /* Mobile responsiveness */
            @media (max-width: 768px) {
                body {
                    padding: 15px;
                    margin: 0;
                }
                
                .container {
                    padding: 20px;
                    margin: 10px 0;
                    border-radius: 8px;
                }
                
                h1 {
                    font-size: 1.8rem;
                    margin-bottom: 15px;
                }
                
                input {
                    padding: 12px;
                    font-size: 16px; /* Prevents zoom on iOS */
                }
                
                button {
                    padding: 12px 20px;
                    font-size: 16px;
                }
                
                .result, .info, .error {
                    padding: 15px;
                    margin: 10px 0;
                }
                
                .video-title {
                    font-size: 1.3rem;
                }
                
                .products-count {
                    font-size: 1.1rem;
                }
            }
            
            @media (max-width: 480px) {
                body {
                    padding: 10px;
                }
                
                .container {
                    padding: 15px;
                }
                
                h1 {
                    font-size: 1.5rem;
                }
                
                .video-title {
                    font-size: 1.2rem;
                }
            }
        </style>
    </head>
    <body>
        <div class="container">
            <h1>🎥 Video Product Finder</h1>
            <div class="info">
                <strong>📝 How it works:</strong> This tool analyzes YouTube video transcripts to find product mentions and provides direct purchase links. Works with videos that have captions/transcripts available.
            </div>
            <input type="url" id="videoUrl" placeholder="Paste YouTube URL here (e.g., https://www.youtube.com/watch?v=...)" />
            <button onclick="analyze()" id="analyzeBtn">🔍 Find Products</button>
            <div id="results"></div>
        </div>
        
        <script>
        async function analyze() {
            const url = document.getElementById('videoUrl').value;
            const results = document.getElementById('results');
            const btn = document.getElementById('analyzeBtn');
            
            if (!url) {
                alert('Please enter a YouTube URL');
                return;
            }
            
            btn.disabled = true;
            btn.textContent = '⏳ Processing...';
            results.innerHTML = '<div class="loading">🔄 Getting transcript from YouTube...</div>';
            
            try {
                const response = await fetch('/analyze', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ url: url })
                });
                
                const data = await response.json();
                
                if (data.error) {
                    results.innerHTML = '<div class="error">❌ Error: ' + data.error + '</div>';
                    return;
                }
                
                let html = '<div class="video-title">📹 ' + data.title + '</div>';
                
                if (data.transcript_info) {
                    html += '<div class="transcript-info">📝 Language: ' + data.transcript_info.language + 
                           (data.transcript_info.is_generated ? ' (Auto-generated)' : ' (Manual)') + '</div>';
                }
                
                if (data.products && data.products.length > 0) {
                    html += '<div class="products-count">🛍️ Found Products (' + data.products.length + '):</div>';
                    data.products.forEach(product => {
                        html += '<div class="result">';
                        html += '<strong>🔗 ' + product.product + '</strong><br>';
                        html += '<a href="' + product.url + '" target="_blank" rel="noopener noreferrer" class="product-link">View Product →</a>';
                        html += '<div class="product-source">Source: ' + product.source + '</div>';
                        html += '</div>';
                    });
                } else {
                    html += '<div class="info">ℹ️ No specific products found in this video transcript.</div>';
                }
                
                results.innerHTML = html;
                
            } catch (error) {
                results.innerHTML = '<div class="error">❌ Network Error: ' + error.message + '</div>';
            } finally {
                btn.disabled = false;
                btn.textContent = '🔍 Find Products';
            }
        }
        
        // Allow Enter key to trigger analysis
        document.getElementById('videoUrl').addEventListener('keypress', function(e) {
            if (e.key === 'Enter') {
                analyze();
            }
        });
        </script>
        
        <!-- Footer with credits and tech stack -->
        <div style="margin-top: 40px; padding: 20px; background: #f8f9fa; border-radius: 8px; text-align: center; font-size: 14px; color: #666; border-top: 1px solid #e0e0e0;">
            <p style="margin-bottom: 10px;">
                Built by <a href="https://x.com/blaketiggy" target="_blank" rel="noopener noreferrer" style="color: #007cba; text-decoration: none;">Blake</a> 
                for <a href="https://x.com/orenmeetsworld" target="_blank" rel="noopener noreferrer" style="color: #007cba; text-decoration: none;">Oren</a>
            </p>
            <p style="font-size: 12px; color: #888; margin: 0;">
                <strong>Tech Stack:</strong> Flask • OpenAI GPT-4o-mini • Perplexity AI • YouTube Transcript API • Cursor AI • Python
            </p>
        </div>
    </body>
    </html>
    '''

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