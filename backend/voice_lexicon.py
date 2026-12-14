"""Multilingual voice-search understanding shared by the Python and browser sides.

Single source of truth for:
  * category words in many languages  -> English search keywords
  * filler words / filler phrases ("where can i", "is there a", "i want to buy")
  * need-states ("i'm hungry" -> food restaurant)
  * common speech-recognition mishearings ("bye" -> "buy")
  * language detection hints (script ranges + Latin-script marker words)
  * localised UI strings for the voice banner

The browser receives ``browser_config()`` as JSON and ``voice_nlu.js`` applies it.
``extract_query`` below is the Python mirror used for typed/URL queries.
"""
import re
import unicodedata

# ----------------------------------------------------------------------
# Category words: English search keyword -> words people say in any language.
# Native-script entries are matched as substrings (no spaces between words in
# many scripts); Latin-script entries are matched on word boundaries after
# accent folding.
# ----------------------------------------------------------------------
CATEGORY_WORDS = {
    "coffee": ["ಕಾಫಿ", "ಕಾಫೀ", "ಟೀ", "ಚಹಾ", "ಕೆಫೆ", 
        "coffee", "cofee", "koffee", "kofi", "kaapi", "kapi", "chai", "tea", "cafe", "caffe", "kaffee",
        "cafeteria", "cafetaria", "cappuccino", "latte", "espresso", "kahve", "kawa", "cafea",
        "café", "caffè", "kaffe", "koffie", "кофе", "кафе",
        "காபி", "கஃபே", "கொஃபி", "காப்பி", "டீ", "தேநீர்",
        "कॉफी", "कॉफ़ी", "काफी", "कैफे", "चाय",
        "కాఫీ", "కాఫీ", "చాయ్", "കാപ്പി", "കോഫി", "ചായ", "কফি", "চা", "کافی", "چائے",
        "قهوة", "قهوه", "كافيه", "コーヒー", "珈琲", "喫茶", "咖啡", "커피", "카페",
    ],
    "shoes": ["ಶೂ", "ಶೂಸ್", "ಚಪ್ಪಲಿ", "ಪಾದರಕ್ಷೆ", "ಬೂಟು", 
        "shoe", "shoes", "shoo", "shoos", "shues", "sneakers", "trainers", "footwear", "boots",
        "sandals", "slippers", "chappal", "joote", "jute", "zapato", "zapatos", "zapatillas",
        "calzado", "chaussure", "chaussures", "baskets", "schuh", "schuhe", "scarpe", "scarpa",
        "sapato", "sapatos", "zapatillas", "buty", "schoen", "schoenen", "ayakkabi", "ayakkabı",
        "ботинки", "обувь",
        "காலணி", "காலணிகள்", "ஷூ", "செருப்பு", "ஷூஸ்",
        "जूते", "जूता", "चप्पल", "जूती", "షూస్", "చెప్పులు", "ചെരിപ്പ്", "ഷൂ", "জুতা", "جوتے", "جوتا",
        "أحذية", "حذاء", "靴", "シューズ", "くつ", "鞋", "鞋子", "运动鞋", "신발", "운동화",
    ],
    "fashion clothes": ["ಬಟ್ಟೆ", "ಬಟ್ಟೆಗಳು", "ಉಡುಪು", "ಫ್ಯಾಷನ್", 
        "clothes", "clothing", "cloths", "fashion", "apparel", "dress", "outfit", "jeans", "shirt",
        "ropa", "moda", "vestido", "vetements", "vêtements", "mode", "kleidung", "abbigliamento",
        "roupa", "roupas", "odziez", "odzież", "giyim", "kleding", "mode",
        "одежда",
        "உடை", "ஆடை", "துணி", "ஆடைகள்", "कपड़े", "कपडे", "फैशन", "వస్త్రాలు", "బట్టలు", "ഡ്രസ്സ്", "വസ്ത്രം",
        "কাপড়", "کپڑے", "ملابس", "موضة", "ファッション", "服", "服装", "时尚", "衣服", "패션", "옷",
    ],
    "sports": ["ಕ್ರೀಡೆ", "ಸ್ಪೋರ್ಟ್ಸ್", "ಜಿಮ್", 
        "sport", "sports", "gym", "fitness", "football", "running", "yoga", "workout",
        "deporte", "deportes", "sportif", "sportartikel", "sportivo", "esporte", "esportes", "spor",
        "спорт",
        "விளையாட்டு", "ஸ்போர்ட்ஸ்", "व्यायाम", "खेल", "स्पोर्ट्स", "క్రీడలు", "കായിക", "খেলা", "کھیل",
        "رياضة", "رياضه", "スポーツ", "運動", "体育", "运动", "스포츠", "운동",
    ],
    "food restaurant": ["ಆಹಾರ", "ಊಟ", "ತಿಂಡಿ", "ಹೋಟೆಲ್", "ರೆಸ್ಟೋರೆಂಟ್", "ರೆಸ್ಟೊರೆಂಟ್", 
        "food", "restaurant", "restaurants", "resturant", "restarant", "restaraunt", "eat", "lunch",
        "dinner", "breakfast", "meal", "snack", "snacks", "takeaway", "khana", "bhojan", "saapad",
        "comida", "restaurante", "comer", "almuerzo", "cena", "nourriture", "manger", "dejeuner",
        "déjeuner", "essen", "restaurants", "mittagessen", "abendessen", "cibo", "ristorante",
        "mangiare", "pranzo", "cena", "refeicao", "refeição", "jedzenie", "restauracja", "yemek",
        "lokanta", "eten", "restaurant",
        "еда", "ресторан",
        "உணவு", "உணவகம்", "சாப்பாடு", "ஹோட்டல்", "சாப்பிட",
        "खाना", "भोजन", "रेस्तरां", "रेस्टोरेंट", "होटल", "ఆహారం", "భోజనం", "హోటల్", "ഭക്ഷണം", "ഹോട്ടൽ",
        "খাবার", "রেস্তোরাঁ", "کھانا", "ریستوران",
        "طعام", "أكل", "اكل", "مطعم", "مطاعم", "食事", "食べ物", "レストラン", "美食", "餐厅", "餐廳", "吃饭",
        "음식", "식당", "밥",
    ],
    "pizza": ["ಪಿಜ್ಜಾ", "pizza", "pizzas", "piza", "pitsa", "पिज़्ज़ा", "पिज्जा", "பிட்சா", "பீட்சா", "بيتزا", "ピザ", "披萨", "피자"],
    "burger": ["ಬರ್ಗರ್", "burger", "burgers", "hamburguesa", "hamburger", "बर्गर", "பர்கர்", "برجر", "バーガー", "ハンバーガー", "汉堡", "버거"],
    "sushi": ["ಸುಶಿ", "sushi", "ramen", "noodles", "सुशी", "சுஷி", "سوشي", "寿司", "寿司店", "寿司", "스시", "초밥"],
    "pharmacy": ["ಔಷಧ", "ಔಷಧಿ", "ಮೆಡಿಕಲ್", "ಫಾರ್ಮಸಿ", 
        "pharmacy", "chemist", "medicine", "medical", "medicines", "farmacia", "pharmacie", "apotheke",
        "apteka", "eczane", "apotheek", "farmácia", "dawai", "dawa",
        "аптека",
        "மருந்து", "மருந்தகம்", "மருந்துக்கடை", "दवा", "दवाई", "दवाइयां", "फार्मेसी", "మందులు", "ഫാർമസി", "ഔഷധ",
        "ফার্মেসি", "دوا", "صيدلية", "ادوية", "أدوية", "薬局", "薬", "药店", "药房", "약국", "약",
    ],
    "optician glasses": ["ಕನ್ನಡಕ", 
        "optician", "opticians", "glasses", "spectacles", "eyewear", "sunglasses", "gafas", "lentes",
        "lunettes", "brille", "occhiali", "oculos", "óculos", "okulary", "gozluk", "gözlük",
        "கண்ணாடி", "चश्मा", "चश्मे", "కళ్లద్దాలు", "కళ్ళజోడు", "കണ്ണട", "চশমা", "نظارة", "نظارات", "メガネ", "眼鏡", "眼镜", "안경",
    ],
    "bank": ["ಬ್ಯಾಂಕ್", "ಎಟಿಎಂ", "ಹಣ", 
        "bank", "banking", "atm", "cash", "money", "banco", "banque", "banca", "bankomat", "banka",
        "банк",
        "வங்கி", "பணம்", "एटीएम", "बैंक", "బ్యాంక్", "ബാങ്ക്", "ব্যাংক", "بینک", "بنك", "مصرف", "銀行", "银行", "은행",
    ],
    "phone electronics": ["ಮೊಬೈಲ್", "ಫೋನ್", "ಲ್ಯಾಪ್‌ಟಾಪ್", 
        "phone", "mobile", "electronics", "laptop", "charger", "telephone", "smartphone", "cellphone",
        "telefono", "teléfono", "telephone", "téléphone", "handy", "elektronik", "elektronika",
        "elettronica", "celular", "telefon", "eletronicos", "eletrônicos", "electronica", "electrónica",
        "мобильный", "телефон",
        "மின்னணு", "மொபைல்", "போன்", "தொலைபேசி", "मोबाइल", "फोन", "फ़ोन", "लैपटॉप", "మొబైల్", "ఫోన్",
        "ഫോൺ", "মোবাইল", "موبائل", "هاتف", "جوال", "إلكترونيات", "電子", "スマホ", "携帯", "手机", "电子", "전자", "휴대폰",
    ],
    "watch accessories": ["ಗಡಿಯಾರ", "ವಾಚ್", "ಆಭರಣ", 
        "watch", "watches", "jewellery", "jewelry", "accessories", "bag", "bags", "handbag", "reloj",
        "montre", "uhr", "orologio", "zegarek", "saat", "horloge", "relogio", "relógio",
        "கடிகாரம்", "வாட்ச்", "நகை", "घड़ी", "घडी", "गहने", "జ్యువెలరీ", "గడియారం", "വാച്ച്", "ঘড়ি", "ساعة", "ساعت", "時計", "手表", "手錶", "시계",
    ],
    "grocery supermarket": ["ದಿನಸಿ", "ಸೂಪರ್ ಮಾರ್ಕೆಟ್", "ತರಕಾರಿ", 
        "grocery", "groceries", "supermarket", "supermarkets", "kirana", "supermercado", "supermarche",
        "supermarché", "supermarkt", "supermercato", "supermarket", "market",
        "супермаркет",
        "பல்பொருள்", "மளிகை", "சூப்பர்மார்க்கெட்", "सुपरमार्केट", "किराना", "सब्जी", "సూపర్ మార్కెట్", "സൂപ്പർമാർക്കറ്റ്",
        "سوبرماركت", "スーパー", "超市", "슈퍼", "마트",
    ],
    "perfume beauty": ["ಸುಗಂಧ", "ಪರ್ಫ್ಯೂಮ್", 
        "perfume", "fragrance", "cosmetics", "makeup", "beauty", "aftershave", "cologne", "parfum",
        "perfumeria", "perfumería", "parfüm", "profumo", "perfumaria", "perfumy", "parfum",
        "வாசனை", "அழகு", "வாசனைத் திரவியம்", "इत्र", "परफ्यूम", "सुगंध", "ब्यूटी", "సువాసన", "സുഗന്ധം",
        "عطر", "عطور", "香水", "香り", "化妆品", "향수",
    ],
    "furniture home": ["ಪೀಠೋಪಕರಣ", "ಫರ್ನಿಚರ್", 
        "furniture", "sofa", "bed", "kitchen", "homeware", "decor", "mueble", "muebles", "meuble",
        "meubles", "mobel", "möbel", "mobili", "movel", "móveis", "meble", "mobilya", "meubels",
        "மரச்சாமான்", "தளபாடம்", "फर्नीचर", "ఫర్నిచర్", "ഫർണിച്ചർ", "أثاث", "家具", "가구",
    ],
    "shop": ["ಅಂಗಡಿ", "ಅಂಗಡಿಗಳು", "ಮಳಿಗೆ", 
        "shop", "shops", "store", "stores", "shopping", "tienda", "tiendas", "magasin", "magasins",
        "geschaft", "geschäft", "laden", "negozio", "negozi", "loja", "lojas", "sklep", "magaza", "mağaza",
        "winkel", "dukaan", "dukan", "dukaanein", "kadai", "kadaigal", "kada", "dukanam",
        "магазин", "கடை", "கடைகள்", "दुकान", "दुकानें", "అంగడి", "దుకాణం", "കട", "দোকান", "دکان",
        "محل", "متجر", "محلات", "店", "商店", "店铺", "ショップ", "お店", "상점", "가게",
    ],
    "ikea": ["ಐಕಿಯಾ", "ikea", "அய்கியா", "இகியா", "आइकिया", "ايكيا", "イケア", "宜家", "이케아"],
    "toys kids": ["ಆಟಿಕೆ", "ಆಟಿಕೆಗಳು", 
        "toys", "toy", "kids", "children", "baby", "juguetes", "jouets", "spielzeug", "giocattoli",
        "brinquedos", "zabawki", "oyuncak", "speelgoed",
        "பொம்மை", "குழந்தை", "खिलौने", "खिलौना", "బొమ్మలు", "കളിപ്പാട്ടം", "ألعاب", "おもちゃ", "玩具", "장난감",
    ],
    "gifts": ["ಉಡುಗೊರೆ", 
        "gift", "gifts", "present", "souvenir", "regalo", "regalos", "cadeau", "cadeaux", "geschenk",
        "presente", "prezent", "hediye", "cadeautje",
        "பரிசு", "तोहफा", "उपहार", "బహుమతి", "സമ്മാനം", "هدية", "هدايا", "ギフト", "プレゼント", "礼物", "선물",
    ],
    "books": ["ಪುಸ್ತಕ", "ಪುಸ್ತಕಗಳು", 
        "book", "books", "bookshop", "bookstore", "libro", "libros", "livre", "livres", "buch",
        "bucher", "bücher", "libri", "livro", "livros", "ksiazki", "książki", "kitap", "boeken",
        "புத்தகம்", "पुस्तक", "किताब", "పుస్తకం", "പുസ്തകം", "كتاب", "كتب", "本", "书", "책",
    ],
    "toilet": ["ಶೌಚಾಲಯ", "ಟಾಯ್ಲೆಟ್", 
        "toilet", "toilets", "restroom", "bathroom", "washroom", "loo", "wc", "aseo", "bano", "baño",
        "toilettes", "toilette", "badezimmer", "bagno", "banheiro", "lazienka", "tuvalet",
        "கழிப்பறை", "टॉयलेट", "शौचालय", "వాష్‌రూమ్", "ശുചിമുറി", "حمام", "مرحاض", "トイレ", "洗手间", "厕所", "화장실",
    ],
    "cinema entertainment": ["ಸಿನಿಮಾ", "ಚಿತ್ರಮಂದಿರ", 
        "cinema", "movie", "movies", "film", "theatre", "theater", "cine", "cinéma", "kino", "cinema",
        "sinema", "bioscoop",
        "திரையரங்கு", "சினிமா", "सिनेमा", "फिल्म", "సినిమా", "സിനിമ", "سينما", "映画", "電影", "电影", "영화",
    ],
    "hairdresser barber": ["ಕ್ಷೌರ", "ಸಲೂನ್", 
        "haircut", "hairdresser", "barber", "salon", "hair", "peluqueria", "peluquería", "coiffeur",
        "friseur", "parrucchiere", "cabeleireiro", "fryzjer", "kuafor", "kuaför", "kapper",
        "முடி", "சலூன்", "बाल", "सैलून", "नाई", "కేశాలంకరణ", "ബാർബർ", "حلاق", "صالون", "美容院", "理发", "미용실",
    ],
}

# Brand names written in other scripts -> the English brand. Matched BEFORE the
# generic category words so "ஜேடி ஸ்போர்ட்ஸ்" becomes "jd sports", not "sports".
BRAND_WORDS = {
    "costa": ["ಕಾಸ್ಟಾ", "கோஸ்டா", "कोस्टा", "كوستا", "コスタ", "코스타", "咖世家", "kosta"],
    "h&m": ["ಎಚ್ ಆಂಡ್ ಎಂ", "எச் அண்ட் எம்", "एच एंड एम", "एच एन एम", "اتش اند ام", "إتش آند إم", "에이치앤엠", "エイチアンドエム"],
    "lidl": ["ಲಿಡ್ಲ್", "லிட்ல்", "लिडल", "ليدل", "リドル", "리들", "利德尔"],
    "clarks": ["கிளார்க்ஸ்", "क्लार्क्स", "كلاركس", "クラークス", "클락스", "其乐"],
    "foot locker": ["ஃபுட் லாக்கர்", "फुट लॉकर", "فوت لوكر", "フットロッカー", "풋락커"],
    "jd sports": ["ஜேடி ஸ்போர்ட்ஸ்", "जेडी स्पोर्ट्स", "جي دي سبورتس", "JDスポーツ", "제이디 스포츠"],
    "primark": ["பிரைமார்க்", "प्राइमार्क", "برايمارك", "プライマーク", "프라이마크"],
    "wasabi": ["வசாபி", "वसाबी", "واسابي", "ワサビ", "와사비"],
    "specsavers": ["ஸ்பெக்ஸேவர்ஸ்", "स्पेक्सेवर्स", "سبيكسيفرز", "スペックセイバーズ", "스펙세이버스"],
    "natwest bank": ["நாட்வெஸ்ட்", "नैटवेस्ट", "ناتويست", "ナットウエスト", "냇웨스트"],
    "metro bank": ["மெட்ரோ வங்கி", "मेट्रो बैंक", "ميترو بنك", "メトロバンク", "메트로 은행"],
    "ikea restaurant": ["இகியா உணவகம்", "आइकिया रेस्तरां", "مطعم ايكيا", "イケアレストラン", "이케아 레스토랑"],
}

# English words that already map through the site's own synonym tables; kept
# here so the JS side can keep them untouched during translation.
PASSTHROUGH_TERMS = {"ikea"}

# ----------------------------------------------------------------------
# Fillers
# ----------------------------------------------------------------------
# Multi-word frames removed before token filtering (longest first).
FILLER_PHRASES = [
    "where can i", "where could i", "where do i", "where should i", "where would i", "where is the",
    "where is a", "where are the", "where are", "where is", "where s the", "where can we", "where do we",
    "how do i get to", "how can i get to", "how do i find", "how can i find", "how do i reach",
    "can you tell me where", "can you show me where", "could you tell me where", "could you show me where",
    "can you help me find", "could you help me find", "can you please", "could you please",
    "tell me where", "show me where", "tell me about", "show me the", "show me some", "show me",
    "take me to the", "take me to", "guide me to", "direct me to", "navigate to", "i want to buy",
    "i want to find", "i want to get", "i want to go to", "i want to see", "i want to eat", "i want to drink",
    "i want to visit", "i want a", "i want some", "i want", "i would like to buy", "i would like to find",
    "i would like to", "i would like a", "i would like some", "i would like", "i d like to", "i d like a",
    "i d like some", "i d like", "i am looking for", "i m looking for", "im looking for", "looking for",
    "i am searching for", "i m searching for", "searching for", "i need to buy", "i need to find",
    "i need to get", "i need a", "i need some", "i need", "we want to", "we are looking for",
    "we need to", "we need", "is there a", "is there an", "is there any", "is there some", "is there",
    "are there any", "are there some", "are there", "do you have any", "do you have a", "do you have",
    "do you sell", "does this mall have", "does the mall have", "does livat have", "do they sell",
    "do they have", "which shop sells", "which shops sell", "which store sells", "which shop has",
    "what shops sell", "what shop sells", "what stores sell", "what shops have", "what is the best",
    "what s the best", "which is the best", "any good", "any nice", "any place to", "any place for",
    "any shop for", "any shop to", "any store for", "a place to", "a place for", "a shop for", "a shop to",
    "a store for", "somewhere to", "somewhere for", "something to", "something for", "some place to",
    "i can buy", "i can get", "i can find", "i can eat", "i can drink", "you can buy", "you can get",
    "can i buy", "can i get", "can i find", "can i have", "can i eat", "can i drink", "may i get",
    "near me", "near here", "nearby", "close to me", "close by", "around me", "around here", "in this mall",
    "in the mall", "in this shopping centre", "in this shopping center", "in the shopping centre",
    "in the shopping center", "at this mall", "at the mall", "in livat", "at livat", "in hammersmith",
    "at hammersmith", "inside the mall", "in this building", "in here", "over here",
    "thank you", "thanks", "please", "kindly",
]

# Single words dropped (English + a few romanised words from other languages).
FILLER_WORDS = {
    "where", "can", "could", "would", "should", "will", "shall", "may", "might", "do", "does", "did",
    "is", "are", "am", "was", "were", "be", "been", "how", "what", "which", "who", "when", "whom", "whose",
    "i", "me", "my", "mine", "we", "us", "our", "you", "your", "he", "she", "it", "they", "them",
    "find", "get", "buy", "bye", "by", "purchase", "look", "looking", "search", "searching", "need",
    "want", "wanna", "gonna", "show", "tell", "take", "go", "going", "visit", "see", "have", "has",
    "there", "any", "some", "a", "an", "the", "to", "in", "at", "on", "of", "for", "from", "with",
    "and", "or", "but", "about", "that", "this", "these", "those", "near", "nearest", "closest",
    "around", "here", "please", "pls", "plz", "hey", "hi", "hello", "ok", "okay", "alright", "um", "uh",
    "like", "just", "also", "available", "sell", "selling", "sells", "sold", "good", "best", "nice",
    "great", "cheap", "place", "places", "cant", "let", "lets", "thanks", "thank", "t", "s", "m", "d", "ll", "re", "ve", "&",
    # Romanised / foreign helper words
    "donde", "puedo", "comprar", "buscar", "encontrar", "quiero", "necesito", "hay", "dónde", "dónde",
    "ou", "puis", "acheter", "trouver", "veux", "cherche", "je", "où", "peut", "on",
    "wo", "kann", "kaufen", "finden", "ich", "suche", "brauche", "gibt", "es", "ein", "eine",
    "dove", "posso", "comprare", "trovare", "cerco", "vorrei", "onde", "posso", "procurar", "quero",
    "gdzie", "kupic", "kupić", "znalezc", "znaleźć", "nerede", "nerde", "alabilirim", "waar", "kan", "ik",
    "kahan", "kahaan", "milega", "milegi", "milta", "chahiye", "chahie", "mujhe", "kidhar", "kaha",
    "pair", "pairs", "kind", "kinds", "type", "types", "sort", "sorts", "one", "ones", "something", "anything",
    "du", "de", "des", "la", "le", "les", "un", "une", "au", "aux", "dans", "pour", "puis", "je", "j", "est", "ce", "que", "il", "y",
    "el", "los", "las", "una", "unos", "unas", "por", "para", "en", "es", "donde",
    "der", "die", "das", "den", "dem", "ein", "einen", "einem", "im", "zum", "zur", "und", "nach", "wie", "ich",
    "il", "lo", "gli", "uno", "di", "da", "per", "con", "che", "dove", "o", "os", "as", "um", "uma", "do", "em", "no", "na",
    "எங்கே", "எங்க", "கிடைக்கும்", "கிடைக்குமா", "வேண்டும்", "எனக்கு", "இருக்கு", "இருக்கிறது", "உள்ளது",
    "कहाँ", "कहां", "मिलेगा", "मिलेगी", "मिलेंगे", "मिलता", "चाहिए", "मुझे", "है", "हैं", "में", "का", "की", "के", "को", "से",
    "ఎక్కడ", "కావాలి", "దొరుకుతుంది", "എവിടെ", "വേണം", "കിട്ടും", "কোথায়", "চাই", "পাব", "পাওয়া",
    "کہاں", "ملے", "ملے گا", "چاہیے", "أين", "اين", "أجد", "اجد", "أريد", "اريد", "هل", "يوجد", "يمكنني", "اشتري", "أشتري",
    "어디", "어디에", "있어요", "있나요", "어디서", "사고", "싶어요",
    "ಎಲ್ಲಿ", "ಸಿಗುತ್ತದೆ", "ಸಿಗುತ್ತೆ", "ಸಿಗುತ್ತವೆ", "ಬೇಕು", "ನನಗೆ", "ಇದೆ", "ಇದೆಯೇ", "ಹೇಳಿ", "ತೋರಿಸಿ", "ಖರೀದಿಸಲು", "ಕೊಳ್ಳಲು",
    "elli", "ellide", "sigutte", "sigutthe", "sigutthade", "beku", "nanage", "ide", "tarisi",
    "hai", "hain", "ka", "ki", "ke", "me", "mein", "mai", "main", "karna", "dikhao", "batao", "bataiye",
    "enga", "engey", "venum", "vendum", "irukku", "irukka", "kidaikkum", "kidaikum", "kitte", "naan",
    "eppadi", "enakku", "sollunga", "kaattunga", "evide", "venam", "kittum", "ekkada", "kavali", "dorukutundi",
}

# Soft fillers only dropped when a more specific word remains ("eat pizza" -> "pizza",
# but "eat" alone stays and means food).
SOFT_FILLERS = {"eat", "eating", "drink", "drinking", "wear", "buy", "shop", "shops", "store", "stores",
                "shopping", "market", "mall", "centre", "center", "thing", "things", "stuff"}

# Need-states: how people describe a need instead of naming a category.
NEED_STATES = {
    "hungry": "food restaurant", "starving": "food restaurant", "famished": "food restaurant",
    "thirsty": "coffee", "sleepy": "coffee", "tired": "coffee",
    "haircut": "hairdresser barber", "birthday": "gifts", "anniversary": "gifts",
}

# Speech engines often mishear common words. Applied on whole words.
MISHEARINGS = {
    "bye": "buy", "buying": "buy", "coughy": "coffee", "cofi": "coffee", "kofi": "coffee",
    "cuffy": "coffee", "coffe": "coffee", "cofee": "coffee", "koffee": "coffee",
    "shoo": "shoes", "shoos": "shoes", "shues": "shoes", "shoez": "shoes",
    "resturant": "restaurant", "restarant": "restaurant", "restraunt": "restaurant",
    "pizzas": "pizza", "peetza": "pizza", "pitza": "pizza",
    "farmacy": "pharmacy", "pharmacies": "pharmacy", "fermacy": "pharmacy",
    "sainsbury": "sainsburys", "sainsburies": "sainsburys",
    "ikeia": "ikea", "ikia": "ikea", "ikeya": "ikea", "ike": "ikea", "eye kia": "ikea",
    "primarc": "primark", "primmark": "primark", "specsaver": "specsavers", "spex savers": "specsavers",
    "lidle": "lidl", "liddle": "lidl", "leedle": "lidl", "fut locker": "foot locker",
    "kosta": "costa", "costa coffee": "costa coffee", "wasabi": "wasabi", "wasaby": "wasabi",
    "eight and m": "h&m", "age and m": "h&m", "h and m": "h&m", "h n m": "h&m", "hm": "h&m",
    "o two": "o2", "oh two": "o2", "j d sports": "jd sports", "jd sport": "jd sports",
    "e e": "ee", "m and s": "m&s", "m s": "m&s", "marks spencer": "m&s", "clarks shoes": "clarks", "clark": "clarks", "clarkes": "clarks",
}

# ----------------------------------------------------------------------
# Language detection
# ----------------------------------------------------------------------
# Script -> (BCP-47 code used for speech recognition, label)
SCRIPT_LANGS = [
    ("ta-IN", "தமிழ் (Tamil)", r"[\u0B80-\u0BFF]"),
    ("hi-IN", "हिन्दी (Hindi)", r"[\u0900-\u097F]"),
    ("te-IN", "తెలుగు (Telugu)", r"[\u0C00-\u0C7F]"),
    ("ml-IN", "മലയാളം (Malayalam)", r"[\u0D00-\u0D7F]"),
    ("kn-IN", "ಕನ್ನಡ (Kannada)", r"[\u0C80-\u0CFF]"),
    ("bn-IN", "বাংলা (Bengali)", r"[\u0980-\u09FF]"),
    ("ar-SA", "العربية (Arabic)", r"[\u0600-\u06FF]"),
    ("ja-JP", "日本語 (Japanese)", r"[\u3040-\u30FF]"),
    ("ko-KR", "한국어 (Korean)", r"[\uAC00-\uD7AF]"),
    ("zh-CN", "中文 (Chinese)", r"[\u4E00-\u9FFF]"),
    ("ru-RU", "Русский (Russian)", r"[\u0400-\u04FF]"),
]

# Latin-script languages recognised from marker words (accent-folded).
LATIN_MARKERS = {
    "es-ES": ["donde", "puedo", "comprar", "quiero", "necesito", "tienda", "hay", "una", "para", "cafe", "zapatos", "comer"],
    "fr-FR": ["ou", "puis", "acheter", "je", "veux", "cherche", "magasin", "des", "une", "pour", "chaussures", "manger"],
    "de-DE": ["wo", "kann", "kaufen", "ich", "finde", "suche", "brauche", "gibt", "geschaft", "schuhe", "essen"],
    "it-IT": ["dove", "posso", "comprare", "vorrei", "cerco", "negozio", "scarpe", "mangiare", "una", "per"],
    "pt-PT": ["onde", "posso", "comprar", "quero", "procuro", "loja", "sapatos", "comer", "uma", "para"],
    "nl-NL": ["waar", "kan", "kopen", "ik", "zoek", "winkel", "schoenen", "eten", "een", "voor"],
    "pl-PL": ["gdzie", "kupic", "chce", "szukam", "sklep", "buty", "jedzenie", "jest"],
    "tr-TR": ["nerede", "nerde", "alabilirim", "istiyorum", "magaza", "ayakkabi", "yemek", "var"],
    "hi-IN": ["kahan", "kahaan", "milega", "milegi", "chahiye", "mujhe", "kidhar", "dikhao", "batao", "joote", "dukaan", "kapde"],
    "ta-IN": ["enga", "engey", "venum", "vendum", "irukku", "kidaikkum", "enakku", "kadai", "sollunga"],
    "te-IN": ["ekkada", "kavali", "dorukutundi", "naaku", "dukanam"],
    "kn-IN": ["elli", "ellide", "sigutte", "sigutthe", "beku", "nanage", "angadi"],
    "ml-IN": ["evide", "venam", "kittum", "enikku", "kada"],
}

LANG_LABELS = {
    "en-GB": "English", "en-US": "English", "en-IN": "English", "es-ES": "Español", "fr-FR": "Français",
    "de-DE": "Deutsch", "it-IT": "Italiano", "pt-PT": "Português", "nl-NL": "Nederlands", "pl-PL": "Polski",
    "tr-TR": "Türkçe", "hi-IN": "हिन्दी", "ta-IN": "தமிழ்", "te-IN": "తెలుగు", "ml-IN": "മലയാളം", "kn-IN": "ಕನ್ನಡ",
    "bn-IN": "বাংলা", "ur-PK": "اردو", "ar-SA": "العربية", "zh-CN": "中文", "ja-JP": "日本語",
    "ko-KR": "한국어", "ru-RU": "Русский",
}

# Order tried when the user leaves the language on Auto and the first guess
# does not understand the speech. Browser languages and the last successful
# language are put in front of this list at runtime.
AUTO_FALLBACK_ORDER = [
    "en-GB", "en-IN", "hi-IN", "ta-IN", "es-ES", "fr-FR", "de-DE", "ar-SA", "te-IN", "kn-IN", "ml-IN",
    "bn-IN", "ur-PK", "zh-CN", "ja-JP", "ko-KR", "it-IT", "pt-PT", "nl-NL", "pl-PL", "tr-TR", "ru-RU",
]

# ----------------------------------------------------------------------
# Localised UI strings (keys used by the voice banner)
# ----------------------------------------------------------------------
UI_STRINGS = {
    "en": {
        "listening": "Listening… speak now", "hearing": "Hearing", "searching": "Searching",
        "heard": "Heard", "showing": "showing", "tapDone": "Tap the mic when done",
        "noHear": "Sorry, I didn't hear that.", "trySaying": "Try saying:", "tryAgain": "Tap mic & try again",
        "farHint": "Voice is faint — move closer or speak up", "retryLang": "Didn't catch that — trying",
        "detected": "Language", "noResults": "No results for", "didYouMean": "Did you mean",
        "pickMatch": "Press Enter or click a match",
    },
    "hi": {
        "listening": "सुन रहा हूँ… अब बोलिए", "hearing": "सुन रहा हूँ", "searching": "खोज रहा हूँ",
        "heard": "सुना", "showing": "दिखा रहा हूँ", "tapDone": "पूरा होने पर माइक दबाएँ",
        "noHear": "माफ़ कीजिए, मैं सुन नहीं पाया।", "trySaying": "ऐसा बोलकर देखें:", "tryAgain": "माइक दबाकर फिर कोशिश करें",
        "farHint": "आवाज़ धीमी है — पास आएँ या ज़ोर से बोलें", "retryLang": "समझ नहीं आया — आज़मा रहा हूँ",
        "detected": "भाषा", "noResults": "कोई परिणाम नहीं:", "didYouMean": "क्या आपका मतलब था",
        "pickMatch": "Enter दबाएँ या किसी परिणाम पर क्लिक करें",
    },
    "ta": {
        "listening": "கேட்கிறேன்… இப்போது பேசுங்கள்", "hearing": "கேட்கிறது", "searching": "தேடுகிறது",
        "heard": "கேட்டது", "showing": "காட்டுகிறது", "tapDone": "முடிந்ததும் மைக்கை தட்டுங்கள்",
        "noHear": "மன்னிக்கவும், கேட்கவில்லை.", "trySaying": "இப்படி சொல்லிப் பாருங்கள்:", "tryAgain": "மைக்கை தட்டி மீண்டும் முயற்சிக்கவும்",
        "farHint": "குரல் மெல்லியது — அருகில் வாருங்கள் அல்லது சத்தமாக பேசுங்கள்", "retryLang": "புரியவில்லை — முயற்சிக்கிறேன்",
        "detected": "மொழி", "noResults": "முடிவுகள் இல்லை:", "didYouMean": "இதைத்தான் சொன்னீர்களா",
        "pickMatch": "Enter அழுத்தவும் அல்லது முடிவை கிளிக் செய்யவும்",
    },
    "te": {
        "listening": "వింటున్నాను… ఇప్పుడు మాట్లాడండి", "hearing": "వింటున్నాను", "searching": "వెతుకుతున్నాను",
        "heard": "విన్నాను", "showing": "చూపిస్తున్నాను", "tapDone": "పూర్తయ్యాక మైక్ నొక్కండి",
        "noHear": "క్షమించండి, వినిపించలేదు.", "trySaying": "ఇలా చెప్పి చూడండి:", "tryAgain": "మైక్ నొక్కి మళ్లీ ప్రయత్నించండి",
        "farHint": "స్వరం తక్కువగా ఉంది — దగ్గరగా రండి లేదా గట్టిగా మాట్లాడండి", "retryLang": "అర్థం కాలేదు — ప్రయత్నిస్తున్నాను",
        "detected": "భాష", "noResults": "ఫలితాలు లేవు:", "didYouMean": "మీరు ఉద్దేశించింది",
        "pickMatch": "Enter నొక్కండి లేదా ఫలితాన్ని క్లిక్ చేయండి",
    },
    "kn": {
        "listening": "ಕೇಳುತ್ತಿದ್ದೇನೆ… ಈಗ ಮಾತನಾಡಿ", "hearing": "ಕೇಳುತ್ತಿದೆ", "searching": "ಹುಡುಕುತ್ತಿದೆ",
        "heard": "ಕೇಳಿದ್ದು", "showing": "ತೋರಿಸುತ್ತಿದೆ", "tapDone": "ಮುಗಿದ ಮೇಲೆ ಮೈಕ್ ಒತ್ತಿ",
        "noHear": "ಕ್ಷಮಿಸಿ, ಕೇಳಿಸಲಿಲ್ಲ.", "trySaying": "ಹೀಗೆ ಹೇಳಿ ನೋಡಿ:", "tryAgain": "ಮೈಕ್ ಒತ್ತಿ ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ",
        "farHint": "ಧ್ವನಿ ಕಡಿಮೆ ಇದೆ — ಹತ್ತಿರ ಬನ್ನಿ ಅಥವಾ ಜೋರಾಗಿ ಮಾತನಾಡಿ", "retryLang": "ಅರ್ಥವಾಗಲಿಲ್ಲ — ಪ್ರಯತ್ನಿಸುತ್ತಿದ್ದೇನೆ",
        "detected": "ಭಾಷೆ", "noResults": "ಫಲಿತಾಂಶಗಳಿಲ್ಲ:", "didYouMean": "ನೀವು ಹೇಳಿದ್ದು",
        "pickMatch": "Enter ಒತ್ತಿ ಅಥವಾ ಫಲಿತಾಂಶ ಕ್ಲಿಕ್ ಮಾಡಿ",
    },
    "es": {
        "listening": "Escuchando… hable ahora", "hearing": "Escuchando", "searching": "Buscando",
        "heard": "Escuché", "showing": "mostrando", "tapDone": "Toque el micro al terminar",
        "noHear": "Lo siento, no le oí.", "trySaying": "Pruebe a decir:", "tryAgain": "Toque el micro y reintente",
        "farHint": "Voz muy baja — acérquese o hable más fuerte", "retryLang": "No entendí — probando",
        "detected": "Idioma", "noResults": "Sin resultados para", "didYouMean": "¿Quiso decir",
        "pickMatch": "Pulse Enter o haga clic en un resultado",
    },
    "fr": {
        "listening": "J'écoute… parlez maintenant", "hearing": "J'entends", "searching": "Recherche",
        "heard": "J'ai entendu", "showing": "affichage de", "tapDone": "Touchez le micro quand vous avez fini",
        "noHear": "Désolé, je n'ai pas entendu.", "trySaying": "Essayez de dire :", "tryAgain": "Touchez le micro et réessayez",
        "farHint": "Voix faible — rapprochez-vous ou parlez plus fort", "retryLang": "Je n'ai pas compris — essai en",
        "detected": "Langue", "noResults": "Aucun résultat pour", "didYouMean": "Vouliez-vous dire",
        "pickMatch": "Appuyez sur Entrée ou cliquez sur un résultat",
    },
    "de": {
        "listening": "Ich höre zu… bitte sprechen", "hearing": "Ich höre", "searching": "Suche",
        "heard": "Verstanden", "showing": "zeige", "tapDone": "Mikrofon antippen, wenn fertig",
        "noHear": "Entschuldigung, ich habe nichts gehört.", "trySaying": "Versuchen Sie:", "tryAgain": "Mikrofon antippen und erneut versuchen",
        "farHint": "Stimme zu leise — näher kommen oder lauter sprechen", "retryLang": "Nicht verstanden — versuche",
        "detected": "Sprache", "noResults": "Keine Ergebnisse für", "didYouMean": "Meinten Sie",
        "pickMatch": "Enter drücken oder Treffer anklicken",
    },
    "it": {
        "listening": "Sto ascoltando… parli ora", "hearing": "Sento", "searching": "Cerco",
        "heard": "Ho sentito", "showing": "mostro", "tapDone": "Tocchi il microfono al termine",
        "noHear": "Mi dispiace, non ho sentito.", "trySaying": "Provi a dire:", "tryAgain": "Tocchi il microfono e riprovi",
        "farHint": "Voce debole — si avvicini o parli più forte", "retryLang": "Non ho capito — provo con",
        "detected": "Lingua", "noResults": "Nessun risultato per", "didYouMean": "Intendeva",
        "pickMatch": "Premi Invio o clicca su un risultato",
    },
    "pt": {
        "listening": "A ouvir… fale agora", "hearing": "A ouvir", "searching": "A procurar",
        "heard": "Ouvi", "showing": "a mostrar", "tapDone": "Toque no microfone ao terminar",
        "noHear": "Desculpe, não ouvi.", "trySaying": "Experimente dizer:", "tryAgain": "Toque no microfone e tente de novo",
        "farHint": "Voz fraca — aproxime-se ou fale mais alto", "retryLang": "Não percebi — a tentar",
        "detected": "Idioma", "noResults": "Sem resultados para", "didYouMean": "Queria dizer",
        "pickMatch": "Prima Enter ou clique num resultado",
    },
    "ar": {
        "listening": "أستمع… تحدث الآن", "hearing": "أسمع", "searching": "جارٍ البحث",
        "heard": "سمعت", "showing": "عرض", "tapDone": "اضغط على الميكروفون عند الانتهاء",
        "noHear": "عذرًا، لم أسمع.", "trySaying": "جرّب أن تقول:", "tryAgain": "اضغط على الميكروفون وحاول مجددًا",
        "farHint": "الصوت خافت — اقترب أو ارفع صوتك", "retryLang": "لم أفهم — أجرّب",
        "detected": "اللغة", "noResults": "لا نتائج لـ", "didYouMean": "هل تقصد",
        "pickMatch": "اضغط Enter أو انقر على نتيجة",
    },
    "zh": {
        "listening": "正在聆听…请说话", "hearing": "正在听", "searching": "正在搜索",
        "heard": "听到", "showing": "显示", "tapDone": "说完后点击麦克风",
        "noHear": "抱歉，我没听清。", "trySaying": "试着说：", "tryAgain": "点击麦克风重试",
        "farHint": "声音太小，请靠近或大声说话", "retryLang": "没听懂，正在尝试",
        "detected": "语言", "noResults": "没有结果：", "didYouMean": "您是不是想说",
        "pickMatch": "按回车或点击结果",
    },
    "ja": {
        "listening": "聞いています…どうぞ話してください", "hearing": "聞き取り中", "searching": "検索中",
        "heard": "認識", "showing": "表示", "tapDone": "終わったらマイクをタップ",
        "noHear": "すみません、聞き取れませんでした。", "trySaying": "こう言ってみてください：", "tryAgain": "マイクをタップして再試行",
        "farHint": "声が小さいです。近づくか大きな声で話してください", "retryLang": "聞き取れません。次を試します：",
        "detected": "言語", "noResults": "結果なし：", "didYouMean": "もしかして",
        "pickMatch": "Enterキーまたは結果をクリック",
    },
    "ko": {
        "listening": "듣고 있어요… 말씀하세요", "hearing": "듣는 중", "searching": "검색 중",
        "heard": "인식됨", "showing": "표시", "tapDone": "끝나면 마이크를 누르세요",
        "noHear": "죄송해요, 듣지 못했어요.", "trySaying": "이렇게 말해 보세요:", "tryAgain": "마이크를 누르고 다시 시도",
        "farHint": "목소리가 작아요. 가까이 오거나 크게 말해 주세요", "retryLang": "이해하지 못했어요. 시도 중:",
        "detected": "언어", "noResults": "결과 없음:", "didYouMean": "혹시",
        "pickMatch": "Enter를 누르거나 결과를 클릭하세요",
    },
}

# ----------------------------------------------------------------------
# Python helpers
# ----------------------------------------------------------------------


def fold(text):
    """Lowercase, strip Latin accents, normalise quotes (keeps non-Latin scripts and '&')."""
    value = unicodedata.normalize("NFKC", str(text or "")).lower().replace("\u2019", "'")
    decomposed = unicodedata.normalize("NFD", value)
    stripped = "".join(ch for ch in decomposed if not _is_latin_mark(ch))
    return unicodedata.normalize("NFC", stripped)


def _nfc(word):
    return unicodedata.normalize("NFC", unicodedata.normalize("NFKC", word))


def _is_latin_mark(ch):
    # Strip only Latin combining accents (U+0300-036F); keep Indic/Arabic vowel signs.
    return 0x0300 <= ord(ch) <= 0x036F


def _is_latin_entry(word):
    return re.fullmatch(r"[a-z0-9 ]+", fold(word)) is not None


def _build_matchers():
    latin = []   # (compiled regex, english)
    native = []  # (compiled regex, english)
    for english, words in BRAND_WORDS.items():
        nat = sorted({_nfc(w) for w in words if not _is_latin_entry(w)}, key=len, reverse=True)
        if nat:
            native.append((re.compile("|".join(re.escape(w) for w in nat)), english))
    for english, words in CATEGORY_WORDS.items():
        lat = sorted({fold(w) for w in words if _is_latin_entry(w)}, key=len, reverse=True)
        nat = sorted({_nfc(w) for w in words if not _is_latin_entry(w)}, key=len, reverse=True)
        if nat:
            native.append((re.compile("|".join(re.escape(w) for w in nat)), english))
        # Latin-script words are only *translated* when they are not already
        # English terms the site understands (English synonyms stay as spoken).
        foreign = [w for w in lat if w not in _ENGLISH_PASSTHROUGH]
        if foreign:
            latin.append((re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(w) for w in foreign) + r")(?![a-z0-9])"), english))
    return latin, native


# English words the site already searches natively; translating them to a broader
# keyword would lose precision ("pizza" must stay "pizza").
_ENGLISH_PASSTHROUGH = {
    "coffee", "cafe", "tea", "chai", "shoes", "shoe", "sneakers", "trainers", "footwear", "boots", "sandals",
    "slippers", "clothes", "clothing", "cloths", "fashion", "apparel", "dress", "outfit", "jeans", "shirt",
    "sport", "sports", "gym", "fitness", "football", "running", "yoga", "workout", "food", "restaurant",
    "restaurants", "eat", "lunch", "dinner", "breakfast", "meal", "snack", "snacks", "takeaway", "pizza",
    "pizzas", "burger", "burgers", "hamburger", "sushi", "ramen", "noodles", "pharmacy", "chemist",
    "medicine", "medical", "medicines", "optician", "opticians", "glasses", "spectacles", "eyewear",
    "sunglasses", "bank", "banking", "atm", "cash", "money", "phone", "mobile", "electronics", "laptop",
    "charger", "telephone", "smartphone", "cellphone", "watch", "watches", "jewellery", "jewelry",
    "accessories", "bag", "bags", "handbag", "grocery", "groceries", "supermarket", "supermarkets",
    "market", "perfume", "fragrance", "cosmetics", "makeup", "beauty", "aftershave", "cologne",
    "furniture", "sofa", "bed", "kitchen", "homeware", "decor", "ikea", "toys", "toy", "kids", "children",
    "baby", "gift", "gifts", "present", "souvenir", "book", "books", "bookshop", "bookstore", "toilet",
    "toilets", "restroom", "bathroom", "washroom", "loo", "wc", "cinema", "movie", "movies", "film",
    "theatre", "theater", "haircut", "hairdresser", "barber", "salon", "hair", "cappuccino", "latte",
    "espresso", "cafeteria", "resturant", "restarant", "restaraunt", "shoo", "shoos", "shues", "kofi",
    "cofee", "koffee", "shop", "shops", "store", "stores", "shopping",
}

_LATIN_MATCHERS, _NATIVE_MATCHERS = _build_matchers()
_PHRASES_SORTED = sorted({fold(p) for p in FILLER_PHRASES}, key=lambda p: (-len(p.split()), -len(p)))
_MISHEAR_MULTI = sorted(((fold(k), v) for k, v in MISHEARINGS.items() if " " in k), key=lambda kv: -len(kv[0]))
_MISHEAR_SINGLE = {fold(k): v for k, v in MISHEARINGS.items() if " " not in k}
# "by"/"bye" only become "buy" in a request frame, never when a brand follows ("by ikea").
_CONTEXT_ONLY = {"by", "bye"}
_FILLER_FOLDED = {fold(w) for w in FILLER_WORDS}
_SOFT_FOLDED = {fold(w) for w in SOFT_FILLERS}
_BRAND_PHRASES = [
    "h&m", "jd sports", "foot locker", "ikea restaurant", "metro bank", "natwest bank", "costa coffee",
]


def translate_phrases(text):
    """Replace category words from other languages with English search keywords."""
    value = fold(text)
    for rx, english in _NATIVE_MATCHERS:
        value = rx.sub(" " + english + " ", value)
    for rx, english in _LATIN_MATCHERS:
        value = rx.sub(" " + english + " ", value)
    return re.sub(r"\s+", " ", value).strip()


def clean_spoken(text):
    """Fix common mishearings and spoken brand spellings."""
    value = fold(text)
    value = re.sub(r"[.!?,;:\"\u201c\u201d\u2018\u2019\u061f\u3002\u3001]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    for src, dst in _MISHEAR_MULTI:
        value = re.sub(r"(?<![a-z0-9&])" + re.escape(src) + r"(?![a-z0-9&])", dst, value)
    words = value.split(" ") if value else []
    out = []
    for i, w in enumerate(words):
        if w in _CONTEXT_ONLY:
            out.append("buy" if i + 1 < len(words) and words[i + 1] in {"coffee", "shoes", "food", "clothes"} else w)
        else:
            out.append(_MISHEAR_SINGLE.get(w, w))
    return " ".join(out)


_FEELINGS = {"hungry", "starving", "famished", "thirsty", "sleepy", "tired"}


def _is_latin_token(token):
    return re.fullmatch(r"[a-z0-9&]+", token) is not None


def _strip_punct(value):
    """Replace punctuation/symbols/separators with spaces; keep letters, marks, digits and '&'."""
    out = []
    for ch in str(value):
        cat = unicodedata.category(ch)
        out.append(" " if (cat[0] in "PSZC" and ch != "&") or ch == "_" else ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def extract_query(text):
    """Turn a spoken or typed request in any supported language into search keywords.

    "where can i buy coffee"            -> "coffee"
    "i'm hungry"                        -> "food restaurant"
    "காபி எங்கே கிடைக்கும்"                -> "coffee"
    "do you sell h and m clothes"       -> "h&m clothes"
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    value = translate_phrases(clean_spoken(raw))
    padded = " " + _strip_punct(value) + " "
    for phrase in _PHRASES_SORTED:
        key = f" {_strip_punct(phrase)} "
        while key in padded:
            padded = padded.replace(key, " ")
    tokens = padded.split()
    kept = [t for t in tokens if t not in _FILLER_FOLDED]
    mapped = []
    for t in kept:
        mapped.extend(NEED_STATES[t].split() if t in _FEELINGS else [t])
    latin = [t for t in mapped if _is_latin_token(t)]
    if latin and len(latin) != len(mapped):
        # Unknown native-script words next to a recognised keyword are leftover
        # filler ("coffee எங்கே கிடைக்கும்" -> "coffee").
        mapped = latin
    specific = [t for t in mapped if t not in _SOFT_FOLDED]
    result = specific or mapped
    if not result:
        return _strip_punct(fold(raw))
    return " ".join(dict.fromkeys(result)).strip()


def detect_language(text):
    """Best-effort language guess ('' if unknown) from script and marker words."""
    value = fold(text)
    if not value.strip():
        return ""
    counts = {}
    for code, _label, pattern in SCRIPT_LANGS:
        n = len(re.findall(pattern, value))
        if n:
            counts[code] = n
    if "ja-JP" in counts:
        return "ja-JP"
    if counts:
        return max(counts, key=counts.get)
    words = set(re.sub(r"[^a-z ]+", " ", value).split())
    best, best_n = "", 0
    for code, markers in LATIN_MARKERS.items():
        n = len(words & {fold(m) for m in markers})
        if n > best_n:
            best, best_n = code, n
    return best if best_n >= 1 else "en-GB"


def browser_config():
    """JSON-serialisable configuration consumed by voice_nlu.js."""
    return {
        "brandWords": BRAND_WORDS,
        "categoryWords": CATEGORY_WORDS,
        "englishPassthrough": sorted(_ENGLISH_PASSTHROUGH),
        "fillerPhrases": FILLER_PHRASES,
        "fillerWords": sorted(FILLER_WORDS),
        "softFillers": sorted(SOFT_FILLERS),
        "needStates": NEED_STATES,
        "mishearings": MISHEARINGS,
        "scriptLangs": [[c, l, p] for c, l, p in SCRIPT_LANGS],
        "latinMarkers": LATIN_MARKERS,
        "langLabels": LANG_LABELS,
        "autoFallback": AUTO_FALLBACK_ORDER,
        "ui": UI_STRINGS,
        "brandPhrases": _BRAND_PHRASES,
    }
