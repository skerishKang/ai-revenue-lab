"""ISO 639 language table for translate target resolution (#2530).

One row per language: (code, korean_name, english_name, native_name).
User-typed target language text is resolved against this table only;
unresolved text never reaches the model prompt (prompt-injection guard).
"""
from __future__ import annotations

MAX_TARGET_LANG_INPUT_CHARS = 60  # tier-limit-keep: 3 bounded language-name input

LANGUAGE_TABLE: tuple[tuple[str, str, str, str], ...] = (
    ("aa", "아파르어", "Afar", "Afaraf"),
    ("ab", "압하지아어", "Abkhazian", "Аҧсуа"),
    ("ae", "아베스타어", "Avestan", "Avesta"),
    ("af", "아프리칸스어", "Afrikaans", "Afrikaans"),
    ("ak", "아칸어", "Akan", "Akan"),
    ("am", "암하라어", "Amharic", "አማርኛ"),
    ("an", "아라곤어", "Aragonese", "Aragonés"),
    ("ar", "아랍어", "Arabic", "العربية"),
    ("as", "아삼어", "Assamese", "অসমীয়া"),
    ("av", "아바르어", "Avaric", "Авар"),
    ("ay", "아이마라어", "Aymara", "Aymar aru"),
    ("az", "아제르바이잔어", "Azerbaijani", "Azərbaycanca"),
    ("ba", "바시키르어", "Bashkir", "Башҡорт"),
    ("be", "벨라루스어", "Belarusian", "Беларуская"),
    ("bg", "불가리아어", "Bulgarian", "Български"),
    ("bh", "비하리어", "Bihari", "बिहारी"),
    ("bi", "비슬라마어", "Bislama", "Bislama"),
    ("bm", "밤바라어", "Bambara", "Bamanankan"),
    ("bn", "벵골어", "Bengali", "বাংলা"),
    ("bo", "티베트어", "Tibetan", "བོད་ཡིག"),
    ("br", "브르타뉴어", "Breton", "Brezhoneg"),
    ("bs", "보스니아어", "Bosnian", "Bosanski"),
    ("ca", "카탈루냐어", "Catalan", "Català"),
    ("ce", "체첸어", "Chechen", "Нохчийн"),
    ("ch", "차모로어", "Chamorro", "Chamorro"),
    ("co", "코르시카어", "Corsican", "Corsu"),
    ("cr", "크리어", "Cree", "ᓀᐦᐃᔭᐍᐏᐣ"),
    ("cs", "체코어", "Czech", "Čeština"),
    ("cu", "교회 슬라브어", "Church Slavic", "Словѣньскъ"),
    ("cv", "추바시어", "Chuvash", "Чӑваш"),
    ("cy", "웨일스어", "Welsh", "Cymraeg"),
    ("da", "덴마크어", "Danish", "Dansk"),
    ("de", "독일어", "German", "Deutsch"),
    ("dv", "디베히어", "Divehi", "ދިވެހި"),
    ("dz", "종카어", "Dzongkha", "རྫོང་ཁ"),
    ("ee", "에웨어", "Ewe", "Eʋegbe"),
    ("el", "그리스어", "Greek", "Ελληνικά"),
    ("en", "영어", "English", "English"),
    ("eo", "에스페란토어", "Esperanto", "Esperanto"),
    ("es", "스페인어", "Spanish", "Español"),
    ("et", "에스토니아어", "Estonian", "Eesti"),
    ("eu", "바스크어", "Basque", "Euskara"),
    ("fa", "페르시아어", "Persian", "فارسی"),
    ("ff", "풀라어", "Fulah", "Fulfulde"),
    ("fi", "핀란드어", "Finnish", "Suomi"),
    ("fj", "피지어", "Fijian", "Vosa Vakaviti"),
    ("fo", "페로어", "Faroese", "Føroyskt"),
    ("fr", "프랑스어", "French", "Français"),
    ("fy", "프리지아어", "Frisian", "Frysk"),
    ("ga", "아일랜드어", "Irish", "Gaeilge"),
    ("gd", "스코틀랜드 게일어", "Scottish Gaelic", "Gàidhlig"),
    ("gl", "갈리시아어", "Galician", "Galego"),
    ("gn", "과라니어", "Guarani", "Avañe'ẽ"),
    ("gu", "구자라트어", "Gujarati", "ગુજરાતી"),
    ("gv", "맨어", "Manx", "Gaelg"),
    ("ha", "하우사어", "Hausa", "Hausa"),
    ("he", "히브리어", "Hebrew", "עברית"),
    ("hi", "힌디어", "Hindi", "हिन्दी"),
    ("ho", "히리모투어", "Hiri Motu", "Hiri Motu"),
    ("hr", "크로아티아어", "Croatian", "Hrvatski"),
    ("ht", "아이티어", "Haitian", "Kreyòl ayisyen"),
    ("hu", "헝가리어", "Hungarian", "Magyar"),
    ("hy", "아르메니아어", "Armenian", "Հայերեն"),
    ("hz", "헤레로어", "Herero", "Otjiherero"),
    ("ia", "인터링구아어", "Interlingua", "Interlingua"),
    ("id", "인도네시아어", "Indonesian", "Bahasa Indonesia"),
    ("ie", "인터링구에어", "Interlingue", "Interlingue"),
    ("ig", "이그보어", "Igbo", "Igbo"),
    ("ii", "쓰촨 이어어", "Sichuan Yi", "ꆆꉙ"),
    ("ik", "이누피악어", "Inupiaq", "Iñupiaq"),
    ("io", "이도어", "Ido", "Ido"),
    ("is", "아이슬란드어", "Icelandic", "Íslenska"),
    ("it", "이탈리아어", "Italian", "Italiano"),
    ("iu", "이누크티투트어", "Inuktitut", "ᐃᓄᒃᑎᑐᑦ"),
    ("ja", "일본어", "Japanese", "日本語"),
    ("jv", "자바어", "Javanese", "Basa Jawa"),
    ("ka", "조지아어", "Georgian", "ქართული"),
    ("kg", "콩고어", "Kongo", "Kikongo"),
    ("ki", "킥쿠유어", "Kikuyu", "Gĩkũyũ"),
    ("kj", "콴야마어", "Kuanyama", "Kuanyama"),
    ("kk", "카자흐어", "Kazakh", "Қазақша"),
    ("kl", "그린란드어", "Kalaallisut", "Kalaallisut"),
    ("km", "크메르어", "Khmer", "ខ្មែរ"),
    ("kn", "칸나다어", "Kannada", "ಕನ್ನಡ"),
    ("ko", "한국어", "Korean", "한국어"),
    ("kr", "카누리어", "Kanuri", "Kanuri"),
    ("ks", "카슈미르어", "Kashmiri", "كشميري"),
    ("ku", "쿠르드어", "Kurdish", "Kurdî"),
    ("kv", "코미어", "Komi", "Коми"),
    ("kw", "콘월어", "Cornish", "Kernewek"),
    ("ky", "키르기스어", "Kyrgyz", "Кыргызча"),
    ("la", "라틴어", "Latin", "Latina"),
    ("lb", "룩셈부르크어", "Luxembourgish", "Lëtzebuergesch"),
    ("lg", "간다어", "Ganda", "Luganda"),
    ("li", "림뷔르흐어", "Limburgish", "Limburgs"),
    ("ln", "링갈라어", "Lingala", "Lingála"),
    ("lo", "라오어", "Lao", "ລາວ"),
    ("lt", "리투아니아어", "Lithuanian", "Lietuvių"),
    ("lu", "루바카탕가어", "Luba-Lulua", "Kiluba"),
    ("lv", "라트비아어", "Latvian", "Latviešu"),
    ("mg", "마다가스카르어", "Malagasy", "Malagasy"),
    ("mh", "마셜어", "Marshallese", "Kajin M̧ajeļ"),
    ("mi", "마오리어", "Maori", "Te Reo Māori"),
    ("mk", "마케도니아어", "Macedonian", "Македонски"),
    ("ml", "말라얄람어", "Malayalam", "മലയാളം"),
    ("mn", "몽골어", "Mongolian", "Монгол"),
    ("mr", "마라티어", "Marathi", "मराठी"),
    ("ms", "말레이어", "Malay", "Bahasa Melayu"),
    ("mt", "몰타어", "Maltese", "Malti"),
    ("my", "미얀마어", "Burmese", "မြန်မာ"),
    ("na", "나우루어", "Nauru", "Dorerin Naoero"),
    ("nb", "보크몰어", "Norwegian Bokmål", "Norsk Bokmål"),
    ("nd", "북녜벨레어", "Ndebele", "isiNdebele"),
    ("ne", "네팔어", "Nepali", "नेपाली"),
    ("ng", "은동가어", "Ndonga", "Oshiwambo"),
    ("nl", "네덜란드어", "Dutch", "Nederlands"),
    ("nn", "뉘노르스크어", "Norwegian Nynorsk", "Norsk Nynorsk"),
    ("no", "노르웨이어", "Norwegian", "Norsk"),
    ("nr", "남녜벨레어", "Ndebele (South)", "isiNdebele"),
    ("nv", "나바호어", "Navajo", "Diné bizaad"),
    ("ny", "냥자어", "Nyanja", "Chinyanja"),
    ("oc", "옥시탄어", "Occitan", "Occitan"),
    ("oj", "오지브와어", "Ojibwa", "ᐊᓂᔑᓈᐯᒧᐎᓐ"),
    ("om", "오로모어", "Oromo", "Afaan Oromoo"),
    ("or", "오리야어", "Oriya", "ଓଡ଼ିଆ"),
    ("os", "오세티아어", "Ossetian", "Ирон"),
    ("pa", "펀자브어", "Punjabi", "ਪੰਜਾਬੀ"),
    ("pi", "팔리어", "Pali", "Pali"),
    ("pl", "폴란드어", "Polish", "Polski"),
    ("ps", "파슈토어", "Pashto", "پښتو"),
    ("pt", "포르투갈어", "Portuguese", "Português"),
    ("qu", "케추아어", "Quechua", "Runa Simi"),
    ("rm", "로만슈어", "Romansh", "Rumantsch"),
    ("rn", "룬디어", "Rundi", "Kirundi"),
    ("ro", "루마니아어", "Romanian", "Română"),
    ("ru", "러시아어", "Russian", "Русский"),
    ("rw", "르완다어", "Kinyarwanda", "Kinyarwanda"),
    ("sa", "산스크리트어", "Sanskrit", "संस्कृतम्"),
    ("sc", "사르데냐어", "Sardinian", "Sardu"),
    ("sd", "신디어", "Sindhi", "سنڌي"),
    ("se", "북부 사미어", "Northern Sami", "Davvisámegiella"),
    ("sg", "상고어", "Sango", "Sängö"),
    ("si", "싱할라어", "Sinhala", "සිංහල"),
    ("sk", "슬로바키아어", "Slovak", "Slovenčina"),
    ("sl", "슬로베니아어", "Slovenian", "Slovenščina"),
    ("sm", "사모아어", "Samoan", "Gagana Samoa"),
    ("sn", "쇼나어", "Shona", "chiShona"),
    ("so", "소말리어", "Somali", "Soomaali"),
    ("sq", "알바니아어", "Albanian", "Shqip"),
    ("sr", "세르비아어", "Serbian", "Српски"),
    ("ss", "스와티어", "Swati", "siSwati"),
    ("st", "남소토어", "Southern Sotho", "Sesotho"),
    ("su", "순다어", "Sundanese", "Basa Sunda"),
    ("sv", "스웨덴어", "Swedish", "Svenska"),
    ("sw", "스와힐리어", "Swahili", "Kiswahili"),
    ("ta", "타밀어", "Tamil", "தமிழ்"),
    ("te", "텔루구어", "Telugu", "తెలుగు"),
    ("tg", "타지크어", "Tajik", "Тоҷикӣ"),
    ("th", "태국어", "Thai", "ไทย"),
    ("ti", "티그리냐어", "Tigrinya", "ትግርኛ"),
    ("tk", "투르크멘어", "Turkmen", "Türkmençe"),
    ("tl", "타갈로그어", "Tagalog", "Tagalog"),
    ("tn", "츠와나어", "Tswana", "Setswana"),
    ("to", "통가어", "Tonga", "Lea Faka-Tonga"),
    ("tr", "터키어", "Turkish", "Türkçe"),
    ("ts", "종가어", "Tsonga", "Xitsonga"),
    ("tt", "타타르어", "Tatar", "Татарча"),
    ("ty", "타히티어", "Tahitian", "Reo Tahiti"),
    ("ug", "위구르어", "Uyghur", "ئۇيغۇرچە"),
    ("uk", "우크라이나어", "Ukrainian", "Українська"),
    ("ur", "우르두어", "Urdu", "اردو"),
    ("uz", "우즈베크어", "Uzbek", "O'zbek"),
    ("ve", "벤다어", "Venda", "Tshivenḍa"),
    ("vi", "베트남어", "Vietnamese", "Tiếng Việt"),
    ("vo", "볼라퓌크어", "Volapük", "Volapük"),
    ("wa", "왈롱어", "Walloon", "Walon"),
    ("wo", "월로프어", "Wolof", "Wolof"),
    ("xh", "코사어", "Xhosa", "isiXhosa"),
    ("yi", "이디시어", "Yiddish", "ייִדיש"),
    ("yo", "요루바어", "Yoruba", "Yorùbá"),
    ("za", "좡어", "Zhuang", "Vahcuengh"),
    ("zh", "중국어", "Chinese", "中文"),
    ("zu", "줄루어", "Zulu", "isiZulu"),
)

LANGUAGE_CODES: frozenset[str] = frozenset(row[0] for row in LANGUAGE_TABLE)

# Common ISO 639-2/3 spellings accepted as aliases for table codes.
_CODE_ALIASES = {
    "eng": "en", "spa": "es", "jpn": "ja", "zho": "zh", "kor": "ko",
    "tha": "th", "vie": "vi", "fra": "fr", "deu": "de", "ita": "it",
    "por": "pt", "rus": "ru", "ara": "ar", "hin": "hi", "tgl": "tl",
    "swa": "sw",
}

_BY_CODE: dict[str, tuple[str, str, str]] = {
    code: (ko, en, native) for code, ko, en, native in LANGUAGE_TABLE
}


def _lookup_keys(code: str, ko: str, en: str, native: str) -> set[str]:
    keys = {code, en.casefold(), native.casefold()}
    stem = ko[:-1] if ko.endswith("어") else ko  # tier-limit-keep: 3 language-name suffix slice
    keys |= {ko, stem, f"{stem}어", f"{stem}어로", f"{stem}언어"}
    if ko.endswith("어"):
        keys.add(f"{ko}로")
    return keys


_LOOKUP: dict[str, str] = {}
for _code, _ko, _en, _native in LANGUAGE_TABLE:
    for _key in _lookup_keys(_code, _ko, _en, _native):
        _LOOKUP.setdefault(_key, _code)
for _alias, _code in _CODE_ALIASES.items():
    _LOOKUP.setdefault(_alias, _code)


def resolve_target_language(raw: object) -> tuple[str, str] | None:
    """Resolve a user-typed language name or code to (code, native name).

    Matching is case-insensitive and accepts Korean '~어/~어로/~언어'
    suffixes. Returns None for empty, over-long, or unknown input so the
    caller can reject it without ever forwarding the raw text onward.
    """
    if not isinstance(raw, str):
        return None
    text = " ".join(raw.strip().split())
    if not text or len(text) > MAX_TARGET_LANG_INPUT_CHARS:
        return None
    code = _LOOKUP.get(text.casefold())
    if code is None:
        return None
    return code, _BY_CODE[code][2]


