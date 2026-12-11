"""Written exercises for the academy's built-in course editions."""

from migrations.language_starters import LESSONS, PHRASES

LANGUAGE_NAMES = {
    "uz": {"uz": "o‘zbek", "en": "ingliz", "ru": "rus", "ko": "koreys"},
    "en": {"uz": "Uzbek", "en": "English", "ru": "Russian", "ko": "Korean"},
    "ru": {"uz": "узбекском", "en": "английском", "ru": "русском", "ko": "корейском"},
    "ko": {"uz": "우즈베크어", "en": "영어", "ru": "러시아어", "ko": "한국어"},
}

LANGUAGE_PROMPTS = {
    "uz": (
        "Birinchi marta uchrashgan kishiga {target} tilida salom bering, ismingizni ayting va uning ismini so‘rang. Uchta ibora yozing.",
        "Kafeda {target} tilida ikkita choy buyurtma qiling, narxini so‘rang va rahmat ayting. Uchta ibora yozing.",
        "Ko‘chada {target} tilida bekatni muloyim so‘rang. Ikkinchi odam nomidan to‘g‘ri borishni ayting. So‘ng yo‘lni qayta aytib berishini so‘rang. Uchta ibora yozing.",
    ),
    "en": (
        "Write three lines in {target}. Greet someone you have just met, say your name, and ask for theirs.",
        "Write three lines in {target}. Order two teas at a café, ask the price, and thank the server.",
        "Write three lines in {target}. Politely ask where the stop is, answer as the other speaker by telling them to go straight, and then ask them to repeat the directions.",
    ),
    "ru": (
        "Напишите три реплики на {target} языке. Поздоровайтесь с незнакомым человеком, представьтесь и спросите его имя.",
        "Напишите три реплики на {target} языке. Закажите в кафе два чая, спросите цену и поблагодарите собеседника.",
        "Напишите три реплики на {target} языке. Вежливо спросите, где остановка. От лица собеседника скажите идти прямо. Затем попросите повторить указание.",
    ),
    "ko": (
        "{target}로 세 문장을 쓰세요. 처음 만난 사람에게 인사하고 자신의 이름을 말한 뒤 상대의 이름을 물어보세요.",
        "{target}로 세 문장을 쓰세요. 카페에서 차 두 잔을 주문하고 가격을 물은 뒤 감사 인사를 하세요.",
        "{target}로 세 문장을 쓰세요. 정류장이 어디인지 정중하게 묻고, 상대방 역할로 똑바로 가라고 답한 뒤, 길 안내를 다시 말해 달라고 요청하세요.",
    ),
}

LANGUAGE_TASKS = (
    (
        (0, 1, 2),
        "a polite greeting, their own name (any name), and a question asking the other person's name",
    ),
    ((1, 2, 5), "a polite order for exactly two teas, a question about the price, and thanks"),
    (
        (0, 3, 5),
        "a polite question about the stop, an instruction to go straight, and a polite request to repeat",
    ),
)


def language_exercise(unit, target):
    phrase_indexes, requirements = LANGUAGE_TASKS[unit]
    localized = {
        locale: (
            LESSONS[unit][locale][0],
            prompts[unit].format(target=LANGUAGE_NAMES[locale][target]),
        )
        for locale, prompts in LANGUAGE_PROMPTS.items()
    }
    example = "\n".join(PHRASES[unit][target][index] for index in phrase_indexes)
    criteria = (
        f"Require all three communicative functions in {LANGUAGE_NAMES['en'][target]}: "
        f"{requirements}. Accept natural equivalent phrasing and minor mistakes that do not "
        f"change the meaning.\nExample answer:\n{example}"
    )
    return localized, criteria


IT_EXERCISES = {
    "html": (
        (
            {
                "uz": "Portfolio sahifasida sayt nomi, loyiha tavsifi va aloqa bo‘limi bor. Har birini qaysi semantik HTML tegiga joylaysiz? Loyiha uchun ikkinchi darajali sarlavhani ham ko‘rsating.",
                "en": "A portfolio contains a site title, a project description, and contact details. Which semantic HTML elements should contain each part? Show a second-level heading for the project.",
                "ru": "У портфолио есть название сайта, описание проекта и контакты. Какие семантические HTML-элементы подходят для каждой части? Покажите заголовок проекта второго уровня.",
                "ko": "포트폴리오에 사이트 제목, 프로젝트 소개, 연락처가 있습니다. 각 부분에 사용할 시맨틱 HTML 요소를 쓰고 프로젝트 제목을 2단계 제목으로 표시하세요.",
            },
            "Require header with h1 for the site title, main containing an article for the project, "
            "h2 for the project heading, and footer for contact information. Accept equivalent prose "
            "or markup.\nExample: <header><h1>Portfolio</h1></header>\n"
            "<main><article><h2>Project</h2><p>Details</p></article></main>\n"
            "<footer>Contact</footer>",
        ),
        (
            {
                "uz": "Uchta loyiha kartasini Flexbox bilan bir qatorga joylang. Oraliq 1rem bo‘lsin va joy yetmaganda kartalar keyingi qatorga o‘tsin. Konteyner CSS’ini yozib, har bir xossani tushuntiring.",
                "en": "Put three project cards on one row using Flexbox, with a 1rem gap. Let them wrap when space runs out. Write the container CSS and explain each property.",
                "ru": "Разместите три карточки в ряд с помощью Flexbox. Задайте промежуток 1rem и перенос карточек при нехватке места. Запишите CSS контейнера и объясните свойства.",
                "ko": "Flexbox로 프로젝트 카드 세 개를 한 줄에 놓고 간격을 1rem으로 설정하세요. 공간이 모자라면 다음 줄로 넘어가도록 컨테이너 CSS를 쓰고 각 속성을 설명하세요.",
            },
            "Require display: flex for a flex row, flex-wrap: wrap for wrapping, and gap: 1rem for "
            "spacing, with each effect explained. Accept different class names and equivalent "
            "valid CSS.\nExample: .cards { display: flex; flex-wrap: wrap; gap: 1rem; }",
        ),
        (
            {
                "uz": "600px va undan tor ekranda menyu havolalari ustma-ust tursin. Rasm kattalashib konteynerdan chiqmasin. CSS yozing va ikki o‘lchamda nimani tekshirishingizni ayting.",
                "en": "Stack the menu links at widths of 600px or less, and keep images inside their containers. Write the CSS and say what you would check at two different screen widths.",
                "ru": "При ширине до 600px включительно разместите ссылки меню вертикально и удержите изображения внутри контейнера. Запишите CSS и опишите проверку на двух размерах экрана.",
                "ko": "화면 너비가 600px 이하일 때 메뉴 링크를 세로로 배치하고, 이미지가 컨테이너를 벗어나지 않게 하세요. CSS를 쓰고 두 화면 너비에서 무엇을 확인할지 설명하세요.",
            },
            "Require a max-width: 600px media query, a vertical menu inside it, image width "
            "constraints that preserve aspect ratio, and checks at both narrow and wider widths. "
            "Accept flex column or a single-column grid.\nExample: img { max-width: 100%; height: auto; }\n"
            "@media (max-width: 600px) { nav { display: flex; flex-direction: column; } }\n"
            "At 400px confirm the menu stacks and images fit. At 900px confirm the normal layout returns.",
        ),
    ),
    "python": (
        (
            {
                "uz": "Foydalanuvchidan butun sonli ballni o‘qing, unga 5 qo‘shing va natijani chiqaring. Python kodini yozing, nima uchun qiymatni o‘zgartirish kerakligini tushuntiring va 8 kiritilganda natijani ayting.",
                "en": "Read an integer score, add 5, and print the result in Python. Explain why conversion is needed and what the output is for input 8.",
                "ru": "Считайте целый балл, прибавьте 5 и выведите результат на Python. Объясните, зачем нужно преобразование, и назовите результат для ввода 8.",
                "ko": "파이썬에서 정수 점수를 입력받아 5를 더하고 출력하는 코드를 쓰세요. 형 변환이 필요한 이유와 8을 입력했을 때 출력되는 값을 설명하세요.",
            },
            "Require converting input text to an integer, adding 5 numerically, printing the result, "
            "and explaining that input() returns text. Input 8 must produce 13. Accept equivalent code.\n"
            "Example: score = int(input())\nprint(score + 5)",
        ),
        (
            {
                "uz": "Python’da [81, 52, 75, 73] ro‘yxatini aylanib chiqing va 75 yoki undan katta ballarni chiqaring. Kodni, natijani va nega 75 chiqishini yozing.",
                "en": "Loop through [81, 52, 75, 73] in Python and print scores of at least 75. Give the code and output, and explain why 75 appears.",
                "ru": "Переберите список [81, 52, 75, 73] на Python и выведите баллы от 75 включительно. Покажите код, вывод и объясните, почему 75 попадает в результат.",
                "ko": "파이썬에서 [81, 52, 75, 73]의 점수를 반복해서 확인하고 75점 이상만 출력하세요. 코드와 출력값을 쓰고 75가 포함되는 이유를 설명하세요.",
            },
            "Require a loop and an inclusive comparison equivalent to score >= 75. Output 81 and "
            "75 in that order. Explanation: exactly 75 meets the inclusive condition.\n"
            "Example: for score in [81, 52, 75, 73]:\n    if score >= 75:\n        print(score)",
        ),
        (
            {
                "uz": "average(scores) funksiyasini yozing. Ro‘yxat bo‘sh bo‘lsa None qaytarsin, aks holda o‘rtachani qaytarsin. [80, 90] va [] uchun natijani ham yozing.",
                "en": "Write average(scores). Return None for an empty list and the mean otherwise. Give the results for [80, 90] and [].",
                "ru": "Напишите average(scores). Для пустого списка верните None, иначе среднее значение. Укажите результаты для [80, 90] и [].",
                "ko": "average(scores) 함수를 작성하세요. 빈 리스트에는 None을 반환하고, 그 외에는 평균을 반환하세요. [80, 90]과 []의 결과를 쓰세요.",
            },
            "Require an empty-list check before division, None for an empty list, and the sum divided "
            "by the count otherwise. Results: 85 (or 85.0) and None. Accept equivalent implementations.\n"
            "Example: def average(scores):\n    if not scores:\n        return None\n"
            "    return sum(scores) / len(scores)",
        ),
    ),
}
