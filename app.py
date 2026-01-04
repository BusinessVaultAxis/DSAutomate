import os
import json
from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
import psycopg2
from psycopg2.extras import RealDictCursor
import pandas as pd
from scraper import analyze_product_data, get_ebay_demand_data, process_image_background
from io import BytesIO
import csv

app = Flask(__name__)
CORS(app)

def get_db_connection():
    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    return conn

@app.route('/api/analyze', methods=['POST'])
def analyze():
    data = request.json
    urls = data.get('urls', [])
    results = []
    
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    
    for url in urls:
        # 1. Scrape Supplier
        product_data = analyze_product_data(url)
        
        # 2. Get eBay Demand
        demand_data = get_ebay_demand_data(product_data['title'])
        product_data['demandScore'] = demand_data['score']
        product_data['demandDetails'] = demand_data['details']
        
        # 3. Save to DB
        cur.execute(
            """
            INSERT INTO products (original_url, title, supplier_price, description, images, quantity, demand_score, demand_details, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *;
            """,
            (
                url,
                product_data['title'],
                product_data['price'],
                product_data['description'],
                product_data['images'], # List, psycopg2 adapts to array? No, need to cast or json
                product_data.get('quantity', 10),
                product_data['demandScore'],
                json.dumps(product_data['demandDetails']),
                'analyzed'
            )
        )
        saved_product = cur.fetchone()
        results.append(saved_product)
        
    conn.commit()
    cur.close()
    conn.close()
    
    return jsonify(results)

@app.route('/api/products', methods=['GET'])
def get_products():
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute("SELECT * FROM products ORDER BY created_at DESC")
    products = cur.fetchall()
    cur.close()
    conn.close()
    return jsonify(products)

@app.route('/api/products/<int:id>', methods=['GET'])
def get_product(id):
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute("SELECT * FROM products WHERE id = %s", (id,))
    product = cur.fetchone()
    cur.close()
    conn.close()
    if product:
        return jsonify(product)
    return jsonify({"message": "Not found"}), 404

@app.route('/api/products/<int:id>', methods=['PUT'])
def update_product(id):
    data = request.json
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    
    # Construct update query dynamically
    fields = []
    values = []
    for key, value in data.items():
        # Map camelCase to snake_case if needed, simplified here
        db_key = key # Assuming frontend sends snake_case or we map it
        if key == 'listingPrice': db_key = 'listing_price'
        if key == 'bulletPoints': db_key = 'bullet_points'
        if key == 'supplierPrice': db_key = 'supplier_price'
        
        fields.append(f"{db_key} = %s")
        values.append(value)
    
    values.append(id)
    query = f"UPDATE products SET {', '.join(fields)} WHERE id = %s RETURNING *"
    
    cur.execute(query, tuple(values))
    updated_product = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    
    if updated_product:
        return jsonify(updated_product)
    return jsonify({"message": "Not found"}), 404

@app.route('/api/products/<int:id>', methods=['DELETE'])
def delete_product(id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM products WHERE id = %s", (id,))
    conn.commit()
    cur.close()
    conn.close()
    return '', 204

@app.route('/api/export', methods=['POST'])
def export_csv():
    ids = request.json.get('ids', [])
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    
    if not ids:
         cur.execute("SELECT * FROM products")
    else:
        cur.execute("SELECT * FROM products WHERE id = ANY(%s)", (ids,))
    
    products = cur.fetchall()
    cur.close()
    conn.close()
    
    # Create CSV
    output = BytesIO()
    writer = pd.DataFrame(products)
    
    # Map to eBay CSV columns (Simplified)
    ebay_df = pd.DataFrame()
    ebay_df['Action'] = ['Add'] * len(products)
    ebay_df['Category'] = 123456 # Placeholder
    ebay_df['Title'] = [p['title'] for p in products]
    ebay_df['Description'] = [p['description'] for p in products]
    ebay_df['StartPrice'] = [p.get('listing_price', '0.00') for p in products]
    ebay_df['Quantity'] = [p['quantity'] for p in products]
    ebay_df['PicURL'] = [','.join(p['images']) if p['images'] else '' for p in products]
    
    ebay_df.to_csv(output, index=False)
    output.seek(0)
    
    return send_file(
        output,
        mimetype='text/csv',
        download_name='ebay_bulk_upload.csv',
        as_attachment=True
    )

if __name__ == '__main__':
    app.run(port=5001)
