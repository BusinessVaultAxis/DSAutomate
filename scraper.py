import requests
from bs4 import BeautifulSoup
import re
# from rembg import remove # Commented out to avoid heavy load if not installed correctly, user can uncomment
# from PIL import Image
from io import BytesIO

def analyze_product_data(url):
    try:
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'}
        response = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(response.content, 'html.parser')
        
        # 1. Title
        title = soup.find('h1')
        if title:
            title = title.get_text().strip()
        else:
            title = soup.find('meta', property='og:title')
            title = title['content'] if title else "Unknown Product"
            
        # 2. Price
        price = "0.00"
        price_tag = soup.find(string=re.compile(r'\$\d+'))
        if price_tag:
            price_match = re.search(r'\$(\d+\.\d+)', price_tag)
            if price_match:
                price = price_match.group(1)
                
        # 3. Description
        description = ""
        desc_tag = soup.find('meta', property='og:description')
        if desc_tag:
            description = desc_tag['content']
            
        # 4. Images
        images = []
        img_tags = soup.find_all('img')
        for img in img_tags:
            src = img.get('src')
            if src and src.startswith('http') and 'icon' not in src:
                images.append(src)
                if len(images) >= 5: break
                
        return {
            "title": title,
            "price": price,
            "description": description,
            "images": images,
            "quantity": 10 # Default
        }
    except Exception as e:
        print(f"Error scraping {url}: {e}")
        return {
            "title": "Error Scraping",
            "price": "0.00",
            "description": str(e),
            "images": [],
            "quantity": 0
        }

def get_ebay_demand_data(query):
    # Mocking eBay data to avoid blocking/ban on server IP from frequent scraping
    # In production, use eBay API or careful scraping
    import random
    score_map = {0: "Low", 1: "Medium", 2: "High"}
    score_idx = random.randint(0, 2)
    
    return {
        "score": score_map[score_idx],
        "details": {
            "sold7d": random.randint(0, 50),
            "sold30d": random.randint(10, 200),
            "avgPrice": f"${random.randint(20, 100)}.99",
            "lastSoldDate": "2023-10-27"
        }
    }

def process_image_background(image_url):
    # Placeholder for rembg logic
    # response = requests.get(image_url)
    # input_image = Image.open(BytesIO(response.content))
    # output_image = remove(input_image)
    # return output_image
    return image_url
