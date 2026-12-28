import difflib
import json
import os
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from openai import OpenAI
from qdrant_client import QdrantClient
from qdrant_client.http import models
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_qdrant import QdrantVectorStore
from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger(__name__)

DEBUG_NO_LLM = os.getenv("DEBUG_NO_LLM", "false").lower() in ("1", "true", "yes")

MAX_NARRATIVE_CHARS = 3000
MAX_REFERENCE_CHARS = 1600
REFERENCE_DOCS = 3
REFERENCE_CHUNKS = 2
PASSPORT_PROFILE_CHARS = 1500
TITLE_MATCH_MIN = 0.5
STRICT_REFERENCE_MODE = os.getenv("STRICT_REFERENCE_MODE", "true").lower() in ("1", "true", "yes")
STRICT_MIN_SIMILARITY = 0.6
EXACT_TITLE_MATCH = 0.75
MAX_TEMPLATE_CHARS = 4000
MAX_DROPPED_SHARE = 0.75
UNFILLED_RE = re.compile(r"_{3,}|…|(?<!\.)\.\.\.(?!\.)|\(\s*\)")
NAME_SLOT_RE = re.compile(
    r"((?:пользования|станции|станцией|предприятия|владельца|владелец))\s+[«\"]?(?:_{3,}|…|\.\.\.)[»\"]?",
    re.IGNORECASE,
)
STATIONS_FILE = os.getenv("REFERENCE_STATIONS_FILE", "./reference_docs/stations.json")
MAX_TABLE_ROWS = 100
MAX_FACTS_CHARS = 6000
MAX_OUTPUT_TOKENS = 6000

TYPICAL_NORMS = """- Максимальная скорость движения маневрового состава по пути необщего пользования: 15 км/ч.
- Скорость при движении вагонами вперёд: не более 3 км/ч.
- Скорость при осаживании вагонов: не более 3 км/ч.
- Скорость при проследовании негабаритных и опасных мест: не более 3 км/ч.
- Остановка маневрового состава перед сбрасывающим башмаком: не менее 5 метров.
- Проверка действия автотормозов: по двум хвостовым вагонам.
- Закрепление вагонов: тормозными башмаками с накатом обода колеса на полоз башмака.
- Управление маневровым локомотивом: по команде составителя поездов по радиосвязи.
- Связь с дежурным по станции: по радиосвязи или телефону.
- Сбрасывающий башмак в нормальном положении: «на сброс», запирается на навесной замок.
- Порядок выезда на путь необщего пользования: по разрешающему показанию светофора, при неисправности — по устному разрешению ДСП.
- Составитель поездов при движении вагонами вперёд находится на первой по ходу движения подножке вагона, следит за свободностью пути.
- Состав маневровой бригады: машинист, помощник машиниста, составитель поездов.

НОРМАТИВНЫЕ ССЫЛКИ ДЛЯ РАЗДЕЛА 6:
- Федеральный закон РФ №17-ФЗ от 10.01.2003 «О железнодорожном транспорте в РФ».
- Транспортный устав железных дорог Российской Федерации.
- Правила технической эксплуатации железных дорог РФ, утверждённые приказом Минтранса России от 21.12.2010 №286.
- Инструкция по движению поездов и маневровой работе на железнодорожном транспорте РФ, утверждённая приказом Минтранса России от 04.06.2012 №162 (приложение №8 к ПТЭ).
- Инструкция по сигнализации на железнодорожном транспорте РФ, утверждённая приказом Минтранса России от 04.06.2012 №162 (приложение №7 к ПТЭ).
- Инструкции, указания и распоряжения ОАО «РЖД», МПС, РФ, Дирекции управления движением.
- Указание МПС №С-175у от 20.02.1992 (по тормозным башмакам).
"""

JUNK_COLUMNS = {"дата внесения изменений", "ф.и.о", "ф.и.о.", "подпись",
                "ф.и.о. должность", "ф.и.о. должность лица внесшего изменение",
                "ф.и.о должность лица внесшего изменения",
                "ф.и.о. должность внесшего изменения"}

SECTION_STRUCTURE = {
    "ОБЩАЯ ХАРАКТЕРИСТИКА ПУТИ НЕОБЩЕГО ПОЛЬЗОВАНИЯ": [
        ("1.1", "Принадлежность железнодорожного пути необщего пользования"),
        ("1.2", "Обслуживание локомотивами"),
        ("1.3", "Место примыкания железнодорожного пути необщего пользования к станции и его границы"),
        ("1.4", "Наличие предохранительного устройства"),
        ("1.5", "Характеристика путевого развития и стрелочного хозяйства"),
        ("1.6", "Допускаемые скорости движения"),
        ("1.7", "Характеристика устройств СЦБ"),
        ("1.8", "Характеристика грузового хозяйства"),
        ("1.9", "Ответственные лица"),
    ],
    "ПОРЯДОК ПОДАЧИ И УБОРКИ ВАГОНОВ": [
        ("2.1", "Порядок обслуживания локомотивами"),
        ("2.2", "Величина максимального состава"),
        ("2.3", "Порядок включения автотормозов"),
        ("2.4", "Порядок согласования движения составов"),
        ("2.5", "Порядок выезда состава со станции"),
        ("2.6", "Порядок следования состава на путь необщего пользования"),
        ("2.7", "Порядок въезда состава на путь необщего пользования"),
        ("2.8", "Порядок обратного следования состава"),
        ("2.9", "Порядок въезда состава на станцию"),
    ],
    "МАНЕВРОВАЯ РАБОТА": [
        ("3.1", "Порядок выполнения маневровой работы"),
        ("3.2", "Порядок расстановки вагонов под грузовые операции"),
        ("3.3", "Порядок приготовления маневровых маршрутов"),
        ("3.4", "Особенности производства маневров в местных условиях"),
    ],
    "ЗАКРЕПЛЕНИЕ ВАГОНОВ": [
        ("4.1", "Порядок и нормы закрепления вагонов"),
        ("4.2", "Регламент выполнения операций по закреплению"),
        ("4.3", "Наличие, порядок хранения и клеймение тормозных башмаков"),
        ("4.4", "Ответственность"),
    ],
    "ТЕХНИКА БЕЗОПАСНОСТИ": [
        ("5.1", "Обязанности работников"),
        ("5.2", "Местные особенности"),
        ("5.3", "Ответственность"),
    ],
    "ДОПОЛНИТЕЛЬНО": [],
}

SUBSECTION_HINTS = {
    "1.1": ["Укажи название предприятия-владельца пути", "Укажи номер пути", "Укажи, на чьём балансе находится путь"],
    "1.2": ["Укажи, кто производит маневровую работу", "Укажи серию локомотива", "Укажи состав маневровой бригады",
            "Укажи наличие/отсутствие собственного локомотива"],
    "1.3": ["Укажи, к какому пути/станции примыкает путь", "Укажи номер стрелочного перевода", "Укажи границы пути",
            "Укажи пикетажные отметки границ"],
    "1.4": ["Укажи наличие предохранительных тупиков или сбрасывающих башмаков",
            "Укажи номера предохранительных устройств", "Укажи их расположение (ПК)", "Опиши порядок их использования"],
    "1.5": ["Укажи полную длину пути", "Укажи полезную длину пути", "Укажи тип рельсов",
            "Укажи максимальный уклон пути", "Укажи минимальный радиус кривой"],
    "1.6": ["Укажи максимальную скорость движения", "Укажи скорость при движении вагонами вперёд",
            "Укажи скорость при осаживании", "Укажи скорость при проследовании негабаритных мест"],
    "1.7": ["Укажи, имеются ли устройства СЦБ", "Укажи, имеются ли распорядительные посты",
            "Опиши, как осуществляется связь с дежурным"],
    "1.8": ["Укажи количество грузовых фронтов", "Укажи расположение каждого фронта",
            "Укажи вместимость каждого фронта", "Укажи средства механизации"],
    "1.9": ["Укажи, кто осуществляет контроль безопасности", "Опиши, как устанавливается список ответственных лиц",
            "Укажи, кто отвечает за техническое состояние пути"],
    "2.1": ["Укажи, каким локомотивом производится подача/уборка", "Укажи, кто отвечает за передвижение",
            "Укажи, запрещено ли использование других подвижных единиц"],
    "2.2": ["Укажи максимальную величину состава", "Укажи, чем ограничена величина состава",
            "Укажи, кто определяет вес маневрового состава"],
    "2.3": ["Опиши порядок включения автотормозов", "Укажи, сколько хвостовых вагонов проверяется",
            "Укажи, кто отвечает за включение автотормозов"],
    "2.4": ["Опиши порядок согласования маневровых операций", "Укажи, кто участвует в согласовании",
            "Опиши порядок передачи информации при неисправности связи"],
    "2.5": ["Укажи, кто выдаёт ключ от сбрасывающего башмака",
            "Укажи, по какому показанию светофора производится выезд",
            "Опиши действия при невозможности открыть светофор"],
    "2.6": ["Опиши порядок следования состава на путь", "Укажи, где находится составитель поездов",
            "Опиши, какие команды передаются машинисту"],
    "2.7": ["Опиши меры, принимаемые ответственным работником перед въездом",
            "Укажи расстояние остановки состава перед башмаком", "Опиши порядок установки сбрасывающего башмака"],
    "2.8": ["Опиши порядок уборки вагонов", "Укажи, кто проверяет габарит погруженного груза",
            "Укажи, что докладывает составитель поездов дежурному"],
    "2.9": ["Укажи, по какому показанию светофора производится въезд", "Опиши действия при неисправности СЦБ",
            "Укажи, кто даёт разрешение на въезд"],
    "3.1": ["Укажи, кто отвечает за передвижение маневрового состава",
            "Укажи, кто распоряжается маневрами по расстановке вагонов",
            "Укажи, разрешены ли маневры двумя локомотивами"],
    "3.2": ["Опиши порядок расстановки вагонов", "Укажи, что запрещается при передвижении вагонов",
            "Укажи, что проверяет составитель перед началом маневров"],
    "3.3": ["Опиши порядок приготовления маневровых маршрутов",
            "Опиши порядок передачи информации о готовности маршрута", "Опиши действия при неисправности радиосвязи"],
    "3.4": ["Укажи, что запрещается работникам предприятия",
            "Опиши порядок маневров при неблагоприятных погодных условиях", "Опиши действия при нарушении габарита"],
    "4.1": ["Укажи, где указаны нормы закрепления", "Укажи, кто производит закрепление вагонов",
            "Опиши формулу расчёта норм закрепления"],
    "4.2": ["Укажи, что докладывает составитель поездов о закреплении",
            "Укажи, какая информация вносится в книгу закрепления", "Опиши порядок уборки тормозных башмаков"],
    "4.3": ["Укажи количество тормозных башмаков у владельца", "Укажи, где они хранятся",
            "Перечисли неисправности башмаков"],
    "4.4": ["Укажи, кто отвечает за правильное закрепление вагонов",
            "Укажи, кто несёт ответственность после отцепки локомотива", "Опиши действия при выявлении нарушений"],
    "5.1": ["Перечисли правила охраны труда", "Опиши меры безопасности при закреплении вагонов",
            "Опиши порядок сцепления и расцепления вагонов"],
    "5.2": ["Перечисли негабаритные и опасные места на пути", "Опиши, как обозначаются негабаритные места",
            "Опиши порядок проследования технологических проездов"],
    "5.3": ["Перечисли требования, которые обеспечивает владелец пути",
            "Укажи, кто отвечает за безопасные условия труда", "Перечисли требования по освещению и содержанию пути"],
}

SUBSECTION_TARGET_CHARS = {
    "1.1": 200, "1.2": 1000, "1.3": 500, "1.4": 2000, "1.5": 800,
    "1.6": 800, "1.7": 300, "1.8": 2500, "1.9": 1200, "2.1": 300,
    "2.2": 500, "2.3": 700, "2.4": 900, "2.5": 600, "2.6": 1800,
    "2.7": 3000, "2.8": 1200, "2.9": 400, "3.1": 700, "3.2": 1200,
    "3.3": 300, "3.4": 600, "4.1": 1200, "4.2": 2000, "4.3": 1800,
    "4.4": 800, "5.1": 1500, "5.2": 1800, "5.3": 800,
}

SUBSECTION_KEYWORDS = {
    "1.1": {"keys": ["company_name", "owner", "принадлеж", "баланс", "владелец"], "tables": [], "requires_data": True},
    "1.2": {"keys": ["locomotive", "локомотив", "маневров", "service_order", "подача", "уборка", "тэм"], "tables": [],
            "requires_data": True},
    "1.3": {"keys": ["junction", "примыкан", "границ", "boundary", "стрелочн", "пикет"], "tables": [],
            "requires_data": True},
    "1.4": {"keys": ["предохранит", "тупик", "сбрасывающ", "башмак", "улавливающ"], "tables": [],
            "requires_data": True},
    "1.5": {"keys": ["длина", "length", "рельс", "rails", "уклон", "радиус", "стрелочн", "шпал", "балласт"],
            "tables": ["длина", "рельс", "ведомость путей", "стрелочн", "шпал"], "requires_data": True},
    "1.6": {"keys": ["скорост", "speed", "км/ч"], "tables": [], "requires_data": False},
    "1.7": {"keys": ["сцб", "сигнализац", "централизац", "блокировк", "распорядительн", "связь"], "tables": [],
            "requires_data": False},
    "1.8": {"keys": ["грузов", "фронт", "front", "площадк", "рамп", "вместим", "механизац", "cargo"],
            "tables": ["фронт", "грузов", "вместим"], "requires_data": True},
    "1.9": {"keys": ["ответствен", "контрол", "безопасн"], "tables": [], "requires_data": False},
    "2.1": {"keys": ["locomotive", "локомотив", "подача", "уборка", "service_order"], "tables": [],
            "requires_data": True},
    "2.2": {"keys": ["состав", "вагон", "вес", "осей", "маневровый состав"], "tables": [], "requires_data": False},
    "2.3": {"keys": ["автотормоз", "тормоз", "опробован"], "tables": [], "requires_data": False},
    "2.4": {"keys": ["согласован", "связь", "радиосвязь"], "tables": [], "requires_data": False},
    "2.5": {"keys": ["выезд", "светофор", "ключ", "башмак"], "tables": [], "requires_data": False},
    "2.6": {"keys": ["следован", "порядок", "составитель"], "tables": [], "requires_data": False},
    "2.7": {"keys": ["въезд", "башмак", "остановк"], "tables": [], "requires_data": False},
    "2.8": {"keys": ["обратн", "уборк", "габарит"], "tables": [], "requires_data": False},
    "2.9": {"keys": ["въезд", "станц", "светофор", "сцб"], "tables": [], "requires_data": False},
    "3.1": {"keys": ["маневров", "передвижен", "локомотив"], "tables": [], "requires_data": False},
    "3.2": {"keys": ["расстановк", "погрузк", "выгрузк"], "tables": [], "requires_data": False},
    "3.3": {"keys": ["маршрут", "приготовлен"], "tables": [], "requires_data": False},
    "3.4": {"keys": ["особенност", "погодн", "габарит"], "tables": [], "requires_data": False},
    "4.1": {"keys": ["закрепл", "противоугон", "башмак", "норм"], "tables": ["закрепл", "противоугон", "башмак"],
            "requires_data": True},
    "4.2": {"keys": ["закрепл", "книга", "доклад"], "tables": ["закрепл", "башмак"], "requires_data": False},
    "4.3": {"keys": ["башмак", "хранен", "клейм"], "tables": ["башмак", "закрепл"], "requires_data": False},
    "4.4": {"keys": ["ответствен", "закрепл"], "tables": [], "requires_data": False},
    "5.1": {"keys": ["охрана труда", "безопасн", "сцепл", "расцепл"], "tables": [], "requires_data": False},
    "5.2": {"keys": ["негабарит", "опасн", "проезд"], "tables": [], "requires_data": False},
    "5.3": {"keys": ["ответствен", "освещен", "содержан"], "tables": [], "requires_data": False},
}

SECTION6_TEMPLATE = """1. По вопросам, не предусмотренным настоящей Инструкцией, работники железнодорожной станции и железнодорожного пути необщего пользования обязаны руководствоваться Федеральным законом Российской Федерации №17-ФЗ от 10.01.2003 «О железнодорожном транспорте в Российской Федерации»; «Уставом железных дорог Российской Федерации»; Правилами технической эксплуатации железных дорог Российской Федерации, утвержденными приказом Минтранса России от 23.06.2022 №250; приложением №2 к Правилам технической эксплуатации железных дорог Российской Федерации — Инструкцией по организации движения поездов и маневровой работы на железнодорожном транспорте Российской Федерации; приложением №1 к Правилам технической эксплуатации железных дорог Российской Федерации — Инструкцией по сигнализации на железнодорожном транспорте Российской Федерации; инструкциями, указаниями и распоряжениями ОАО «РЖД», МПС, РФ, Дирекции управления движением и другими действующими документами по обеспечению безопасности движения поездов, сохранности вагонного парка и охраны труда.
2. Причастные работники железнодорожной станции, эксплуатационного локомотивного депо и железнодорожного пути необщего пользования{company} обязаны исполнять требования настоящей Инструкции в полном объеме и изучать данную Инструкцию не реже одного раза в год по состоянию на 1 января.
3. На владельца железнодорожного пути необщего пользования возлагается ответственность за подготовку и обучение ответственных работников порядку закрепления и применения норм закрепления подвижного состава на железнодорожном пути необщего пользования, согласно требованиям, отраженным в настоящей Инструкции.
4. Перевод стрелок, закрепление вагонов тормозными башмаками на железнодорожном пути необщего пользования{company} выполняются составителем поездов железнодорожной станции с оплатой по соглашению сторон.
5. Все изменения и дополнения в настоящую Инструкцию вносятся порядком, предусмотренным для разработки и утверждения настоящей Инструкции.
6. С момента ввода в действие настоящей Инструкции требования ранее действовавшей Инструкции о порядке обслуживания и организации движения на железнодорожном пути необщего пользования{company}, примыкающем{station}, считать утратившими силу."""


class StationInstructionAI:
    def __init__(
            self,
            qdrant_url: str = "http://qdrant:6333",
            api_url: str = "http://host.docker.internal:11435/v1",
            api_key: str = "sk-local-key",
            model_name: str = "qwen3-8b"
    ):
        self.collection_name = "station_instructions"
        self.model_name = model_name

        self.qdrant = QdrantClient(url=qdrant_url, timeout=30.0, check_compatibility=False)
        self.embeddings = HuggingFaceEmbeddings(
            model_name="cointegrated/rubert-tiny2",
            model_kwargs={'device': 'cpu'},
            encode_kwargs={'normalize_embeddings': True}
        )
        self.vector_store = QdrantVectorStore(
            client=self.qdrant,
            collection_name=self.collection_name,
            embedding=self.embeddings
        )
        self._ref_sources: list[str] | None = None
        self._used_templates: set[tuple[str, str]] = set()
        self._core_facts = ""
        self.missing_data: list[dict] = []

        self.client = OpenAI(
            base_url=api_url,
            api_key=api_key,
            timeout=300.0,
            max_retries=1,
        )

    @staticmethod
    def _normalize_spaces(text: str) -> str:
        text = re.sub(r'[ \t]+', ' ', text)
        text = re.sub(r' *\n *', '\n', text)
        text = re.sub(r'\n{3,}', '\n\n', text)
        text = re.sub(r' +([.,!?;:])', r'\1', text)
        return text.strip()

    def _clean_text(self, text: str) -> str:
        if not text:
            return ""
        return self._normalize_spaces(text)

    def _extract_structured_facts(self, passport_data: dict) -> dict:
        facts = {
            "meta": {},
            "general": {},
            "narrative": [],
            "tables_length": [],
            "tables_rails": [],
            "tables_cargo": [],
            "tables_brakes": [],
            "all_tables": [],
        }

        meta = passport_data.get("meta", {})
        if isinstance(meta, dict):
            for k, v in meta.items():
                if v:
                    facts["meta"][k] = v

        for item in passport_data.get("source_narrative", []):
            if isinstance(item, dict):
                title = str(item.get("title") or "").strip()
                text = str(item.get("text") or "").strip()
                if text:
                    facts["narrative"].append({"title": title, "text": text})

        sec1 = passport_data.get("section_1_general_characteristics") or {}
        if isinstance(sec1, dict):
            for k, v in sec1.items():
                if isinstance(v, dict) and v.get("available"):
                    facts["general"][k] = v.get("data")
                elif v:
                    facts["general"][k] = v

        for table in passport_data.get("source_tables", []):
            if not isinstance(table, dict):
                continue
            title = str(table.get("title", "")).lower()
            record = {
                "title": table.get("title"),
                "headers": table.get("headers", []),
                "rows": table.get("rows", []),
            }
            facts["all_tables"].append(record)

            if "длина" in title or "ведомость путей" in title:
                facts["tables_length"].append(record)
            elif "рельс" in title:
                facts["tables_rails"].append(record)
            elif "грузов" in title or "фронт" in title:
                facts["tables_cargo"].append(record)
            elif "башмак" in title or "закрепл" in title or "противоугон" in title:
                facts["tables_brakes"].append(record)

        return facts

    def _render_table(self, table: dict) -> str:
        headers = table.get("headers") or []
        rows = table.get("rows") or []

        keep_idx = []
        for i, h in enumerate(headers):
            h_norm = str(h).strip().lower().rstrip(":")
            if h_norm in JUNK_COLUMNS:
                continue
            if "подпись" in h_norm or "ф.и.о" in h_norm:
                continue
            if "дата внесения" in h_norm:
                continue
            keep_idx.append(i)

        lines = [f"--- {table.get('title', 'Без названия')} ---"]
        if headers and keep_idx:
            lines.append(" | ".join(str(headers[i]) for i in keep_idx))
        for row in rows[:MAX_TABLE_ROWS]:
            if isinstance(row, list):
                if keep_idx:
                    lines.append(" | ".join(str(row[i]) for i in keep_idx if i < len(row)))
                else:
                    lines.append(" | ".join(str(c) for c in row))
        return "\n".join(lines)

    def _iter_leaves(self, data, prefix=""):
        if isinstance(data, dict):
            for k, v in data.items():
                yield from self._iter_leaves(v, f"{prefix}.{k}" if prefix else str(k))
        elif isinstance(data, list):
            for i, v in enumerate(data):
                yield from self._iter_leaves(v, f"{prefix}[{i}]")
        else:
            yield prefix, data

    def _facts_for_subsection(self, facts: dict, subsection_num: str) -> str:
        cfg = SUBSECTION_KEYWORDS.get(subsection_num, {})
        keys_lower = [k.lower() for k in cfg.get("keys", [])]
        table_kw = [k.lower() for k in cfg.get("tables", [])]

        if not keys_lower and not table_kw:
            return ""
        parts = []
        for source_name, source in (("meta", facts.get("meta", {})),
                                    ("general", facts.get("general", {}))):
            for path, value in self._iter_leaves(source):
                last = path.split(".")[-1].lower()
                value_str = (
                    str(value) if not isinstance(value, (dict, list))
                    else json.dumps(value, ensure_ascii=False)
                )
                if any(kw in last for kw in keys_lower) or any(kw in value_str.lower() for kw in keys_lower):
                    if isinstance(value, (dict, list)):
                        parts.append(f"[{source_name}.{path}]\n{json.dumps(value, ensure_ascii=False)}")
                    else:
                        parts.append(f"[{source_name}.{path}]: {value}")
        for item in facts.get("narrative", []):
            text = item.get("text", "")
            if any(kw in text.lower() for kw in keys_lower):
                parts.append(f"[текст техпаспорта]:\n{text[:MAX_NARRATIVE_CHARS]}")
        if table_kw:
            for t in facts.get("all_tables", []):
                title = str(t.get("title", "")).lower()
                if any(kw in title for kw in table_kw):
                    parts.append(self._render_table(t))

        result = "\n\n".join(parts)
        if len(result) > MAX_FACTS_CHARS:
            result = result[:MAX_FACTS_CHARS]
        return result

    @staticmethod
    def _metadata_filter(**conditions) -> models.Filter:
        must = []
        for key, value in conditions.items():
            match = models.MatchAny(any=value) if isinstance(value, list) else models.MatchValue(value=value)
            must.append(models.FieldCondition(key=f"metadata.{key}", match=match))
        return models.Filter(must=must)

    @staticmethod
    def _passport_profile(passport_data: dict) -> str:
        meta = passport_data.get("meta") or {}
        parts = [str(meta.get("company_name") or ""), str(meta.get("station_name") or "")]
        for item in passport_data.get("source_narrative") or []:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
        return "\n".join(p for p in parts if p)[:PASSPORT_PROFILE_CHARS]

    @staticmethod
    def _mentions_station(source: str, station: str) -> bool:
        return bool(re.search(rf"(?<![а-яё]){re.escape(station.lower())}(?![а-яё])", source.lower()))

    def _same_division_sources(self, sources: list[str], station: str) -> list[str]:
        try:
            with open(STATIONS_FILE, encoding="utf-8") as f:
                divisions = {k.strip().lower(): str(v).strip() for k, v in json.load(f).items()}
        except FileNotFoundError:
            return []
        except Exception as e:
            log.warning(f"Не удалось прочитать справочник станций {STATIONS_FILE}: {e}")
            return []
        division = divisions.get(station)
        if not division:
            return []
        neighbours = [name for name, div in divisions.items() if div == division and name != station]
        return [s for s in sources if any(self._mentions_station(s, name) for name in neighbours)]

    def _select_reference_sources(self, passport_data: dict) -> list[str]:
        station = str((passport_data.get("meta") or {}).get("station_name") or "").strip().lower()
        try:
            profiles, _ = self.qdrant.scroll(
                self.collection_name,
                scroll_filter=self._metadata_filter(kind="profile"),
                limit=500,
                with_payload=True,
            )
            sources = [p.payload["metadata"]["source"] for p in profiles]
            same_station = [s for s in sources if station and self._mentions_station(s, station)]
            same_division = self._same_division_sources(sources, station)
            similar = [
                d.metadata["source"]
                for d in self.vector_store.similarity_search(
                    self._passport_profile(passport_data),
                    k=REFERENCE_DOCS,
                    filter=self._metadata_filter(kind="profile"),
                )
            ]
        except Exception as e:
            log.warning(f"Не удалось подобрать эталонные инструкции: {e}")
            return []

        chosen = list(dict.fromkeys(same_station + same_division + similar))[:REFERENCE_DOCS]
        log.info(f"=== [ОТЛАДКА] Эталоны для станции '{station}': {chosen} ===")
        return chosen

    @staticmethod
    def _title_stems(text: str) -> set[str]:
        return {w[:5] for w in re.findall(r"[а-яё]{4,}", text.lower())}

    def _retrieve_references(self, subsection_num: str, subsection_title: str) -> str:
        if not self._ref_sources:
            return ""
        try:
            section = int(subsection_num.split(".")[0])
            section_filter = self._metadata_filter(kind="subsection", section=section, source=self._ref_sources)
            candidates, _ = self.qdrant.scroll(
                self.collection_name, scroll_filter=section_filter, limit=500, with_payload=True,
            )
            wanted = self._title_stems(subsection_title)
            best: dict[str, tuple[float, str]] = {}
            for point in candidates:
                md = point.payload["metadata"]
                stems = self._title_stems(md["title"])
                score = len(wanted & stems) / max(len(wanted | stems), 1)
                if score >= TITLE_MATCH_MIN and score > best.get(md["source"], (0.0, ""))[0]:
                    best[md["source"]] = (score, point.payload["page_content"].strip())
            if len(best) < len(self._ref_sources):
                for d in self.vector_store.similarity_search(
                    subsection_title, k=REFERENCE_CHUNKS * len(self._ref_sources), filter=section_filter,
                ):
                    best.setdefault(d.metadata["source"], (0.0, d.page_content.strip()))
        except Exception as e:
            log.warning(f"Не удалось получить референс для '{subsection_num} {subsection_title}': {e}")
            return ""

        ordered = [best[s][1] for s in self._ref_sources if s in best][:REFERENCE_CHUNKS]
        per_chunk = MAX_REFERENCE_CHARS // max(len(ordered), 1)
        ref = "\n---\n".join(chunk[:per_chunk] for chunk in ordered)
        log.info(f"=== [ОТЛАДКА] Референс найден: {len(ref)} символов из {len(ordered)} эталонов ===")
        return ref

    @staticmethod
    def _core_facts_text(passport_data: dict) -> str:
        meta = passport_data.get("meta") or {}
        lines = [f"{key}: {value}" for key, value in meta.items() if value and not isinstance(value, (dict, list))]
        try:
            from appendices_builder import _build_track_registry
            registry = _build_track_registry(passport_data)
        except Exception as e:
            log.warning(f"Не удалось собрать сведения о путях: {e}")
            registry = None
        for row in (registry or {}).get("rows") or []:
            path, purpose, start, end, full, useful = row[:6]
            side, slope = row[9], row[10]
            line = f"путь № {path}: назначение {purpose}, от {start} до {end}, полная длина {full} м, полезная {useful} м"
            if slope != "-":
                line += f", максимальный уклон {slope} ‰ в сторону {side}"
            lines.append(line)
        return "\n".join(lines)

    def _reference_template(self, subsection_num: str, subsection_title: str) -> tuple[str, str] | None:
        if not self._ref_sources:
            return None
        try:
            section = int(subsection_num.split(".")[0])
            candidates, _ = self.qdrant.scroll(
                self.collection_name,
                scroll_filter=self._metadata_filter(kind="subsection", section=section, source=self._ref_sources),
                limit=500,
                with_payload=True,
            )
        except Exception as e:
            log.warning(f"Не удалось получить шаблон для '{subsection_num} {subsection_title}': {e}")
            return None
        wanted = self._title_stems(subsection_title)
        best: dict[str, tuple[float, str, str]] = {}
        for point in candidates:
            md = point.payload["metadata"]
            stems = self._title_stems(md["title"])
            score = len(wanted & stems) / max(len(wanted | stems), 1)
            if (md["source"], md["title"]) in self._used_templates:
                continue
            if score >= TITLE_MATCH_MIN and score > best.get(md["source"], (0.0, "", ""))[0]:
                best[md["source"]] = (score, md["title"], point.payload["page_content"])
        ranked = [s for s in self._ref_sources if s in best]
        if not ranked:
            return None
        source = next((s for s in ranked if best[s][0] >= EXACT_TITLE_MATCH),
                      max(ranked, key=lambda s: best[s][0]))
        _, title, text = best[source]
        self._used_templates.add((source, title))
        body = text.split("\n", 1)[1] if text.startswith(title) and "\n" in text else text
        return body.strip()[:MAX_TEMPLATE_CHARS], source

    def _dedupe_lines(self, text: str) -> str:
        lines = text.split("\n")
        seen = set()
        result = []
        for line in lines:
            norm = line.strip().lower()
            if not norm:
                result.append(line)
                continue
            if norm in seen:
                continue
            seen.add(norm)
            result.append(line)
        return "\n".join(result)

    @staticmethod
    def _generate_fixed_41() -> str:
        """Жестко зашитый текст для подраздела 4.1 (без вызова LLM)."""
        return """Порядок и нормы закрепления на железнодорожном пути необщего пользования указаны в Приложении №4 настоящей Инструкции. Исходными данными для расчета норм закрепления является продольный профиль железнодорожного пути необщего пользования (Приложение №5). Расчет норм закрепления подвижного состава представлен в Приложении №6.

Закрепление вагонов, поданных на железнодорожный путь необщего пользования, производится составителем поездов железнодорожной станции до отцепки локомотива тормозными башмаками владельца железнодорожного пути необщего пользования с накатом обода колеса на полоз тормозного башмака.

Расчет норм закрепления на грузовых фронтах железнодорожного пути необщего пользования произведен согласно пунктов 8 (подпункт 3), 12, 15 приложения №12 ИДП, утв. приказом Минтранса России от 23.06.2022г. №250, с учетом усиления закрепления на штормовой ветер (нормы увеличиваются на 7 тормозных башмаков на каждые 200 осей), по формуле:

\\[
K = \\frac{N \\times (4i + 1)}{200} + \\frac{7 \\times N}{200}
\\]

где K – необходимое количество тормозных башмаков;
N – количество осей в составе (группе);
i – максимальная величина уклона пути в тысячных;
(4i+1) – количество тормозных башмаков на каждые 200 осей.

Запрещается оставление вагонов на любой срок без закрепления или закрепленных с нарушением норм, указанных в Приложении №4 к настоящей Инструкции, на участках пути, где не рассчитана норма закрепления, а также без наката обода колеса на полоз тормозного башмака. Запрещается использовать посторонние предметы или станционные тормозные башмаки для закрепления подвижного состава."""

    def _generate_subsection(self, section_name: str, subsection_num: str,
                             subsection_title: str, facts_text: str,
                             appendices_titles: list[str] = None) -> str:

        # Если это 4.1 - возвращаем жесткий текст
        if subsection_num == "4.1":
            log.info(f"=== [ОТЛАДКА] Подраздел {subsection_num}: сгенерирован по шаблону (без LLM) ===")
            return self._generate_fixed_41()

        if STRICT_REFERENCE_MODE and not DEBUG_NO_LLM:
            template = self._reference_template(subsection_num, subsection_title)
            if template:
                strict = self._generate_from_template(subsection_num, subsection_title, template[0], template[1],
                                                      facts_text, appendices_titles)
                if strict:
                    return strict

        hints = SUBSECTION_HINTS.get(subsection_num, [])
        hints_text = "\n".join(f"- {h}" for h in hints)
        reference = self._retrieve_references(subsection_num, subsection_title)
        reference_block = ""
        if reference:
            reference_block = (
                "\nПРИМЕР СТИЛЯ И СТРУКТУРЫ из утверждённых инструкций (факты из этого блока использовать ЗАПРЕЩЕНО,\n"
                "он нужен только чтобы понять, каким языком и как структурировать текст;\n"
                "многоточия «…» в нём — скрытые данные, их не копируй, а бери значения из ДАННЫХ):\n"
                f"{reference}\n"
            )

        target = SUBSECTION_TARGET_CHARS.get(subsection_num, 800)
        min_chars = max(150, int(target * 0.8))
        max_chars = int(target * 1.2)

        if facts_text.strip():
            data_block = f"ДАННЫЕ ИЗ ТЕХПАСПОРТА:\n{facts_text}"
        else:
            data_block = "ДАННЫЕ ИЗ ТЕХПАСПОРТА: отсутствуют. Напиши текст, опираясь на типовые нормативы."

        apps_text = ""
        if appendices_titles:
            apps_text = "\nДОСТУПНЫЕ ПРИЛОЖЕНИЯ (ссылайся на них, если уместно, например: 'согласно Приложению 2'):\n" + "\n".join(
                f"- {t}" for t in appendices_titles)

        prompt = f"""Напиши подраздел {subsection_num} "{subsection_title}" инструкции по эксплуатации железнодорожного пути необщего пользования.
{reference_block}
ОТРАЗИ:
{hints_text}

{data_block}
{apps_text}

ТИПОВЫЕ НОРМАТИВНЫЕ ЗНАЧЕНИЯ (можно использовать, если в ДАННЫХ нет конкретных):
{TYPICAL_NORMS}

ТРЕБОВАНИЯ:
- Объём: {min_chars}-{max_chars} символов. Пиши развёрнуто в этих рамках.
- Официальный технический язык, как в нормативном документе.
- ФОРМУЛЫ: Оформляй все математические формулы в LaTeX. Формулу внутри предложения оборачивай в \\(...\\), а отдельную формулу — в \\[...\\]. Используй команды \\frac{{...}}{{...}}, \\times, \\le, \\ge и аналогичные. Не заключай формулы в Markdown-блоки и не используй символ $ для обозначения формул.
- ЗАПРЕЩЕНО: выдумывать номера путей, номера стрелочных переводов, номера тупиков, пикеты, названия организаций (типа ООО «ТрансЛогистик»). Используй только то, что есть в ДАННЫХ.
- РАЗРЕШЕНО: использовать типовые нормативные значения из блока выше, раскрывать общий порядок действий.
- НЕ повторяй один и тот же абзац дважды. Если нечего добавить — заканчивай.
- Не повторяй заголовок подраздела в начале текста.

ТЕКСТ ПОДРАЗДЕЛА {subsection_num}:"""

        log.info(f"=== [ОТЛАДКА] Подраздел {subsection_num}: {subsection_title} ===")
        log.info(f"=== [ОТЛАДКА] facts_text: {len(facts_text)} символов ===")
        log.info(f"=== [ОТЛАДКА] reference: {len(reference)} символов ===")
        log.info(f"=== [ОТЛАДКА] target_chars: {target} (min={min_chars}, max={max_chars}) ===")
        log.info(f"=== [ОТЛАДКА] Промпт: {len(prompt)} символов ===")
        log.info("=" * 60)

        if DEBUG_NO_LLM:
            return (f"[ОТЛАДКА] facts_text={len(facts_text)}, "
                    f"reference={len(reference)}, prompt={len(prompt)}, "
                    f"target={target}.")

        for attempt in range(1, 3):
            try:
                response = self.client.chat.completions.create(
                    model=self.model_name,
                    messages=[
                        {"role": "system", "content":
                            "Ты пишешь официальные инструкции для железнодорожных путей необщего пользования. "
                            "Используй ТОЛЬКО факты из блока ДАННЫЕ ИЗ ТЕХПАСПОРТА. "
                            "Если данных нет — используй типовые нормативные значения из блока выше. "
                            "Никогда не выдумывай номера путей, пикеты, названия организаций. "
                            "Не повторяй один и тот же абзац дважды. Не зацикливайся. "
                            "Все математические формулы записывай в LaTeX: внутри предложения — в \\(...\\), "
                            "отдельной строкой — в \\[...\\]. Дроби записывай через \\frac{a}{b}. "
                            "Не используй символ $ для формул."},
                        {"role": "user", "content": prompt}
                    ],
                    temperature=0.4,
                    max_tokens=MAX_OUTPUT_TOKENS,
                    top_p=0.9,
                    frequency_penalty=0.2,
                )
                if getattr(response, "usage", None):
                    log.info(
                        f"=== [ТОКЕНЫ] {subsection_num} (попытка {attempt}): "
                        f"prompt={response.usage.prompt_tokens}, "
                        f"completion={response.usage.completion_tokens}, "
                        f"total={response.usage.total_tokens} ==="
                    )

                result = response.choices[0].message.content
                if result and len(result.strip()) > 50:
                    result = self._postprocess_text(self._clean_text(result))
                    result, dropped = self._drop_unfilled_sentences(result)
                    if dropped:
                        log.info(f"=== {subsection_num}: удалено предложений с пропусками: {len(dropped)} ===")
                        self.missing_data += [{"subsection": subsection_num, "sentence": s} for s in dropped]
                    return result

                log.warning(f"=== {subsection_num}: пустой/короткий ответ на попытке {attempt} ===")
            except Exception as e:
                log.exception(f"Ошибка генерации подраздела {subsection_num} (попытка {attempt}): {e}")
        return ""

    @staticmethod
    def _drop_unfilled_sentences(text: str) -> tuple[str, list[str]]:
        entries, dropped = [], []
        for paragraph in text.split("\n"):
            kept = []
            for sentence in re.split(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z0-9«\"-])", paragraph):
                if not UNFILLED_RE.search(sentence):
                    kept.append(sentence)
                    continue
                without_names = NAME_SLOT_RE.sub(r"\1", sentence)
                if UNFILLED_RE.search(without_names):
                    dropped.append(sentence)
                else:
                    kept.append(re.sub(r"\s+([,.;:])", r"\1", without_names))
            entries.append(" ".join(kept).strip())

        def list_item(value: str) -> bool:
            return bool(value) and (value[0].islower() or value[0] in "-–•" or value[0].isdigit())

        paragraphs = []
        for i, entry in enumerate(entries):
            if not entry:
                continue
            if entry.endswith(":") and i + 1 < len(entries) and not entries[i + 1]:
                following = next((e for e in entries[i + 1:] if e), "")
                if not list_item(following):
                    continue
            paragraphs.append(entry)
        return "\n".join(paragraphs), dropped

    @staticmethod
    def _similarity(template: str, text: str) -> float:
        def norm(value: str) -> str:
            value = re.sub(r"…|\.\.\.|_{3,}", " ", value.lower())
            return re.sub(r"\s+", " ", value).strip()
        return difflib.SequenceMatcher(None, norm(template), norm(text)).ratio()

    def _generate_from_template(self, subsection_num: str, subsection_title: str, template: str, source: str,
                                facts_text: str, appendices_titles: list[str] | None) -> str:
        data_block = "\n".join(part for part in (self._core_facts, facts_text.strip()) if part) or "отсутствуют"
        apps_text = "\n".join(f"- {t}" for t in appendices_titles or []) or "- нет"
        prompt = f"""Ниже ШАБЛОН подраздела «{subsection_title}» из утверждённой инструкции этой дороги. Проверяющие требуют именно этих формулировок и построения предложений.

Перепиши ШАБЛОН ДОСЛОВНО:
- сохрани все предложения, их порядок и построение, слова и обороты; не добавляй новых предложений и не перефразируй;
- многоточия «…» и «...» — скрытые данные: замени каждое значением из ДАННЫХ ИЗ ТЕХПАСПОРТА (номер пути, станция, предприятие, пикет, уклон, количество и т. п.);
- стандартные значения (скорости движения, расстояния остановки и т. п.) бери из ТИПОВЫХ НОРМ, если в ДАННЫХ их нет;
- если нужного значения нет ни в ДАННЫХ, ни в ТИПОВЫХ НОРМАХ — поставь «______», ничего не выдумывай;
- не подменяй один вид данных другим: код станции — не её название, количество — не номер пути, пикеты одного объекта — не пикеты другого; если подходящего значения нет — ставь «______»;
- если предложение описывает то, чего по ДАННЫМ на этом пути точно нет (например, лишний грузовой фронт или стрелочный перевод), удали только это предложение;
- номера приложений сверяй со списком ПРИЛОЖЕНИЯ;
- математические формулы записывай в LaTeX: внутри предложения — в \\(...\\), отдельной строкой — в \\[...\\]. Используй \\frac{{...}}{{...}} для дробей, \\times для умножения, \\le и \\ge для неравенств. Не используй символ $ для формул;
- выведи только текст подраздела, без заголовка и пояснений.

ШАБЛОН:
{template}

ДАННЫЕ ИЗ ТЕХПАСПОРТА:
{data_block}

ТИПОВЫЕ НОРМЫ:
{TYPICAL_NORMS}

ПРИЛОЖЕНИЯ:
{apps_text}

ТЕКСТ ПОДРАЗДЕЛА {subsection_num}:"""

        best_text, best_score = "", -1.0
        messages = [
            {"role": "system", "content":
                "Ты заполняешь шаблоны официальных инструкций для железнодорожных путей необщего пользования. "
                "Текст шаблона переносишь дословно, меняешь только скрытые данные. Никогда не выдумываешь данные. "
                "Математические формулы оформляй в LaTeX: внутри текста — \\(...\\), отдельной строкой — \\[...\\]."},
            {"role": "user", "content": prompt},
        ]
        for attempt in range(2):
            try:
                response = self.client.chat.completions.create(
                    model=self.model_name, messages=messages, temperature=0.1, max_tokens=MAX_OUTPUT_TOKENS,
                )
            except Exception as e:
                log.exception(f"Ошибка строгой генерации подраздела {subsection_num}: {e}")
                break
            raw = response.choices[0].message.content or ""
            text = self._postprocess_text(self._clean_text(raw))
            score = self._similarity(template, text)
            log.info(f"=== [ШАБЛОН] {subsection_num}: «{source}», совпадение {score:.2f}, попытка {attempt + 1} ===")
            if score > best_score:
                best_text, best_score = text, score
            if score >= STRICT_MIN_SIMILARITY:
                break
            messages += [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": "Текст слишком отличается от ШАБЛОНА. Перепиши ШАБЛОН ещё раз дословно, "
                                            "меняя только многоточия на данные или на «______»."},
            ]
        if best_text and best_score < STRICT_MIN_SIMILARITY:
            log.warning(f"=== [ШАБЛОН] {subsection_num}: текст отличается от эталона (совпадение {best_score:.2f}) ===")
        cleaned, dropped = self._drop_unfilled_sentences(best_text)
        if dropped and len(cleaned) < len(best_text) * (1 - MAX_DROPPED_SHARE):
            log.warning(f"=== [ШАБЛОН] {subsection_num}: пропусков слишком много ({len(dropped)} предложений), "
                        f"подраздел будет написан в обычном режиме ===")
            return ""
        if dropped:
            log.info(f"=== [ШАБЛОН] {subsection_num}: удалено предложений с пропусками: {len(dropped)} ===")
            self.missing_data += [{"subsection": subsection_num, "sentence": s} for s in dropped]
        return cleaned

    def _postprocess_text(self, text: str) -> str:
        if not text:
            return ""
        text = self._dedupe_lines(text)

        # Удаление зацикливания
        text = re.sub(r'(\b\d+(?:\.\d+)*\.?\s*)(?:\1){3,}', r'\1', text)
        text = re.sub(r'(\b\w+\b\s+)(?:\1){5,}', r'\1', text)

        return self._normalize_spaces(text)

    def _generate_section6(self, passport_data: dict, appendices_titles: list[str] | None) -> str:
        log.info("=== Раздел 6: ДОПОЛНИТЕЛЬНО (по шаблону) ===")
        meta = passport_data.get("meta") or {}
        company = str(meta.get("company_name") or "").strip()
        station = str(meta.get("station_name") or "").strip()
        text = SECTION6_TEMPLATE.format(
            company=f" {company}" if company else "",
            station=f" к железнодорожной станции {station}" if station else "",
        )
        if appendices_titles:
            items = [re.sub(r"^Приложение\s+(\d+)\.\s*", r"\1. ", t) for t in appendices_titles]
            text += "\n\n**ПЕРЕЧЕНЬ ПРИЛОЖЕНИЙ**\n" + "\n".join(items)
        return text

    def generate_section(self, section_name: str, passport_data: dict, appendices_titles: list[str] = None) -> str:
        try:
            log.info(f"=== Генерация раздела: {section_name} ===")

            if section_name == "ДОПОЛНИТЕЛЬНО":
                return self._generate_section6(passport_data, appendices_titles)

            if self._ref_sources is None:
                self._ref_sources = self._select_reference_sources(passport_data)
                self._core_facts = self._core_facts_text(passport_data)

            facts = self._extract_structured_facts(passport_data)

            log.info(f"=== [ОТЛАДКА] meta: {facts['meta']} ===")
            log.info(f"=== [ОТЛАДКА] general keys: {list(facts['general'].keys())} ===")
            log.info(f"=== [ОТЛАДКА] narrative: {len(facts['narrative'])} ===")
            log.info(f"=== [ОТЛАДКА] all_tables: {len(facts['all_tables'])} ===")

            subsections = SECTION_STRUCTURE.get(section_name, [("1.1", "Общие сведения")])
            log.info(f"Подразделов: {len(subsections)}")
            jobs = []
            for num, title in subsections:
                facts_text = self._facts_for_subsection(facts, num)
                jobs.append((num, title, facts_text))

            results = {}
            max_workers = min(len(jobs), 1)

            log.info(f"Запуск {len(jobs)} подразделов в {max_workers} потоков")

            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                future_to_num = {}
                for num, title, facts_text in jobs:
                    future = pool.submit(
                        self._generate_subsection,
                        section_name=section_name,
                        subsection_num=num,
                        subsection_title=title,
                        facts_text=facts_text,
                        appendices_titles=appendices_titles,
                    )
                    future_to_num[future] = (num, title)

                for future in as_completed(future_to_num):
                    num, title = future_to_num[future]
                    try:
                        part = future.result()
                        if part and len(part) > 50:
                            results[num] = (title, part)
                            log.info(f"    Подраздел {num}: {len(part)} символов")
                        else:
                            log.warning(f"    Подраздел {num}: пустой ответ")
                            results[num] = (title, "[ОШИБКА ГЕНЕРАЦИИ]")
                    except Exception as e:
                        log.exception(f"    Подраздел {num}: ошибка {e}")
                        results[num] = (title, "[ОШИБКА ГЕНЕРАЦИИ]")
            parts = []
            for num, title in subsections:
                if num in results:
                    title, text = results[num]
                    lines = text.splitlines()
                    header_full = f"{num}. {title}".strip().lower()
                    header_short = title.strip().lower()
                    while lines:
                        first = lines[0].strip().lstrip("#* ").rstrip(" :.").lower()
                        if not first or first == header_full or first == header_short:
                            lines.pop(0)
                        else:
                            break
                    text = "\n".join(lines).strip()
                    parts.append(f"{num}. {title}\n\n{text}")
                else:
                    parts.append(f"{num}. {title}\n\n[ОШИБКА]")

            result = "\n\n".join(parts)
            log.info(f"=== Раздел '{section_name}' готов: {len(result)} символов ===")
            return result

        except Exception as e:
            log.exception(f"Ошибка генерации раздела {section_name}: {e}")
            return f"[ОШИБКА: {str(e)}]"
