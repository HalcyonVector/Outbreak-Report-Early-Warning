"""Auditable lexical extraction for eight languages and country normalization."""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

import pycountry

# English, Spanish, French, Portuguese, Arabic, Chinese, Hindi and Russian terms.
# Keep API queries short by using the first (canonical English) name for each disease.
LEXICON = {
    "avian_influenza": (3, "avian influenza|bird flu|h5n1|h5n6|gripe aviar|grippe aviaire|influenza aviária|إنفلونزا الطيور|禽流感|बर्ड फ्लू|птичий грипп"),
    "cholera": (2, "cholera|cólera|choléra|الكوليرا|霍乱|हैजा|холера"),
    "covid19": (2, "covid-19|covid19|sars-cov-2|新冠肺炎|कोविड-19|ковид"),
    "dengue": (1, "dengue|حمى الضنك|登革热|डेंगू|денге"),
    "ebola": (3, "ebola|bundibugyo|sudan virus|ébola|إيبولا|埃博拉|इबोला|эбола"),
    "marburg": (3, "marburg|marburgo|ماربورغ|马尔堡|मारबर्ग|марбург"),
    "measles": (2, "measles|sarampión|rougeole|sarampo|الحصبة|麻疹|खसरा|корь|кори"),
    "mers": (3, "mers|mers-cov|middle east respiratory syndrome|متلازمة الشرق الأوسط التنفسية|中东呼吸综合征"),
    "mpox": (3, "mpox|monkeypox|viruela símica|variole du singe|varíola dos macacos|جدري القردة|猴痘|मंकीपॉक्स|оспа обезьян"),
    "nipah": (3, "nipah|نيباه|尼帕|निपाह|нипах"),
    "polio": (3, "polio|poliovirus|poliomyelitis|poliomielitis|poliomyélite|شلل الأطفال|脊髓灰质炎|पोलियो|полиомиелит"),
    "yellow_fever": (2, "yellow fever|fiebre amarilla|fièvre jaune|febre amarela|الحمى الصفراء|黄热病|पीत ज्वर|жёлтая лихорадка"),
    "lassa": (3, "lassa fever|lassa|fièvre de lassa|febre de lassa|حمى لاسا|拉沙热|ласса"),
    "rift_valley_fever": (3, "rift valley fever|fiebre del valle del rift|fièvre de la vallée du rift|حمى الوادي المتصدع|裂谷热"),
    "cchf": (3, "crimean-congo hemorrhagic fever|crimean-congo haemorrhagic fever|cchf|fièvre hémorragique de crimée-congo"),
    "chikungunya": (2, "chikungunya|شيكونغونيا|基孔肯雅热|चिकनगुनिया|чикунгунья"),
    "hepatitis_a": (1, "hepatitis a|hépatite a|hepatite a|甲型肝炎|हेपेटाइटिस ए"),
    "hepatitis_e": (2, "hepatitis e|hépatite e|hepatite e|戊型肝炎|हेपेटाइटिस ई"),
    "diphtheria": (2, "diphtheria|difteria|diphtérie|الدفتيريا|白喉|डिप्थीरिया|дифтерия"),
    "pertussis": (1, "pertussis|whooping cough|coqueluche|tos ferina|السعال الديكي|百日咳|काली खांसी|коклюш"),
    "meningitis": (2, "meningitis|meningococcal disease|méningite|meningite|التهاب السحايا|脑膜炎|मेनिन्जाइटिस|менингит"),
    "hantavirus": (2, "hantavirus|hantavírus|فيروس هانتا|汉坦病毒|हंतावायरस|хантавирус"),
    "legionellosis": (1, "legionnaires' disease|legionellosis|legionelosis|légionellose"),
    "plague": (2, "bubonic plague|pneumonic plague|yersinia pestis|peste bubónica|peste pulmonaire|鼠疫|чума"),
    "zika": (2, "zika|زيكا|寨卡|ज़ीका|зика"),
    "oropouche": (2, "oropouche|أوروبوش|奥罗普切|оропуш"),
    "west_nile": (2, "west nile virus|west nile fever|virus del nilo occidental|virus du nil occidental|西尼罗病毒"),
    "anthrax": (2, "anthrax|ántrax|charbon bactéridien|الجمرة الخبيثة|炭疽|एंथ्रेक्स|сибирская язва"),
    "malaria": (1, "malaria|paludismo|paludisme|الملاريا|疟疾|मलेरिया|малярия"),
    "rabies": (1, "rabies|rabia|rage humaine|raiva humana|داء الكلب|狂犬病|रेबीज|бешенство"),
    "gastroenteritis": (1, "gastroenteritis|acute diarrhoeal disease|acute diarrheal disease|gastro-entérite|胃肠炎"),
    "food_poisoning": (1, "food poisoning|foodborne illness|intoxicación alimentaria|intoxication alimentaire|食物中毒"),
    "unknown_syndrome": (2, "disease of unknown cause|unexplained outbreak|undiagnosed disease|unidentified illness|maladie d'origine inconnue|未知疾病"),
}

COUNTRY_ALIASES = {
    "USA": ("United States", "U.S.", "USA", "Estados Unidos", "États-Unis", "美国"),
    "GBR": ("United Kingdom", "England", "Scotland", "Wales", "Northern Ireland", "U.K.", "Reino Unido"),
    "COD": ("Democratic Republic of the Congo", "Democratic Republic of Congo", "DR Congo", "DRC", "RD Congo", "RDC"),
    "COG": ("Republic of the Congo", "Republic of Congo", "Congo-Brazzaville"),
    "CHN": ("China", "Chine", "中国", "चीन", "Китай", "الصين"),
    "IND": ("India", "Inde", "Índia", "भारत", "印度", "Индия", "الهند"),
    "CIV": ("Ivory Coast", "Côte d'Ivoire"), "KOR": ("South Korea", "Republic of Korea"),
    "PRK": ("North Korea",), "VNM": ("Vietnam", "Viet Nam"), "RUS": ("Russia", "Россия"),
    "IRN": ("Iran",), "SYR": ("Syria",), "TZA": ("Tanzania", "United Republic of Tanzania"),
    "VEN": ("Venezuela",), "BOL": ("Bolivia",), "LAO": ("Laos",), "PSE": ("Palestine", "Gaza Strip"),
    "TWN": ("Taiwan",), "TUR": ("Turkey", "Türkiye"), "CZE": ("Czech Republic",),
    "ARE": ("United Arab Emirates", "UAE"), "BRA": ("Brazil", "Brasil", "巴西"),
    "EGY": ("Egypt", "مصر", "埃及"), "DEU": ("Germany", "Deutschland", "Alemania", "Allemagne"),
    "ESP": ("Spain", "España", "Espanha", "Espagne"), "MEX": ("Mexico", "México"),
    "SSD": ("South Sudan", "Soudan du Sud", "Sudán del Sur"), "SAU": ("Saudi Arabia", "Arabie saoudite"),
    "MMR": ("Myanmar", "Burma"), "CPV": ("Cape Verde",), "SWZ": ("Swaziland",), "TLS": ("East Timor",),
}

INDIA_STATES = (
    "Andaman and Nicobar Islands", "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chandigarh",
    "Chhattisgarh", "Delhi", "Goa", "Gujarat", "Haryana", "Himachal Pradesh", "Jammu and Kashmir",
    "Jharkhand", "Karnataka", "Kerala", "Ladakh", "Lakshadweep", "Madhya Pradesh", "Maharashtra",
    "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Puducherry", "Punjab", "Rajasthan",
    "Sikkim", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
)

UPDATE = re.compile(r"\b(?:update\s+\d+|situation update|outbreak update|follow[- ]up)\b", re.IGNORECASE)
UNUSUAL = re.compile(r"\b(?:novel|unusual|unexplained|first (?:case|outbreak|time)|nuevo|inhabituel)\b", re.IGNORECASE)
OUTBREAK = re.compile(r"\b(?:outbreak|cases?|deaths?|cluster|infected|brotes?|casos?|épidémie|cas|surto|casos|вспышка)\b|疫情|病例|प्रकोप|تفشي", re.IGNORECASE)


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower().replace("’", "'"))
    return "".join(char for char in decomposed if not unicodedata.combining(char)
                   or "DEVANAGARI" in unicodedata.name(char, ""))


def matcher(term: str):
    # Chinese aliases can occur inside a run with no word delimiters.
    value = re.escape(normalize(term))
    return value if any("CJK" in unicodedata.name(char, "") for char in term) else rf"(?<!\w){value}(?!\w)"


DISEASE_PATTERNS = {key: re.compile("|".join(map(matcher, aliases.split("|"))))
                    for key, (_, aliases) in LEXICON.items()}


def diseases(text: str) -> tuple[str, ...]:
    normalized = normalize(text)
    return tuple(key for key, pattern in DISEASE_PATTERNS.items() if pattern.search(normalized))


@lru_cache(maxsize=1)
def country_patterns():
    names = {normalize(country.name): country.alpha_3 for country in pycountry.countries
             if country.alpha_3 not in {"COG", "COD", "KOR", "PRK", "CHN-TW"}}
    names.update({normalize(alias): key for key, aliases in COUNTRY_ALIASES.items() for alias in aliases})
    pattern = re.compile("|".join(matcher(name) for name in sorted(names, key=lambda name: (-len(name), name))))
    return names, pattern


def countries(text: str) -> tuple[str, ...]:
    names, pattern = country_patterns()
    return tuple(dict.fromkeys(names[match.group()] for match in pattern.finditer(normalize(text))))


def country_code(text: str) -> str:
    found = countries(text)
    if found:
        return found[0]
    try:
        return pycountry.countries.lookup(text).alpha_3 if text.strip() else ""
    except LookupError:
        return ""


def admin_area(text: str, country: str) -> str:
    if country == "IND":
        for state in INDIA_STATES:
            if re.search(matcher(state), normalize(text)):
                return state
    return ""


def count_mentions(text: str, nouns: str) -> int | None:
    number = r"(\d{1,3}(?:[,\u202f ]\d{3})+|\d+)"
    pattern = rf"(?<!\w){number}\s+(?:(?:new|reported|suspected|confirmed|human|laboratory-confirmed)\s+)*(?:{nouns})\b"
    mentions = re.findall(pattern, normalize(text))
    return max((int(re.sub(r"\D", "", match)) for match in mentions), default=None)


@dataclass(frozen=True)
class Mention:
    disease: str
    country: str
    admin1: str
    cases: int | None
    deaths: int | None
    unusual: bool
    update: bool


def extract(document) -> list[Mention]:
    text = f"{document.title}. {document.snippet}"
    disease_names = diseases(document.title) or diseases(document.snippet)
    if not disease_names or (document.source == "gdelt" and not OUTBREAK.search(text)):
        return []
    explicit = country_code(document.country)
    country_names = (explicit,) if explicit else countries(document.title)
    if not country_names:
        snippet_countries = countries(document.snippet[:380])
        country_names = snippet_countries if len(snippet_countries) == 1 else ()
    if not country_names and not explicit and admin_area(document.title, "IND"):
        country_names = ("IND",)
    # A broad digest with several diseases and countries does not establish pairings.
    if len(disease_names) > 1 and len(country_names) > 1:
        return []
    cases = count_mentions(text, "cases?|casos?|cas|случа[яев]+|casos confirmados")
    deaths = count_mentions(text, "deaths?|fatalities|muertes?|décès|deces|óbitos|obitos")
    single_pair = len(disease_names) == len(country_names) == 1
    return [Mention(disease, country, document.admin1 or admin_area(text, country),
                    cases if single_pair else None, deaths if single_pair else None,
                    bool(UNUSUAL.search(text)), bool(UPDATE.search(document.title)))
            for disease in disease_names for country in country_names]
