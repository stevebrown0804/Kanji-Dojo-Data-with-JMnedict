import argparse
from collections import defaultdict
from contextlib import closing
import csv
from dataclasses import dataclass
import gzip
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from unicodedata import normalize
from urllib.parse import urlsplit
from xml.etree import ElementTree
from xml.parsers import expat


BASE_VERSION = 15
DATABASE_VERSION = 18
BATCH_SIZE = 10_000
PROJECT_DIR = Path(__file__).resolve().parent
INPUT_DIR = PROJECT_DIR / "parser_data"
VERIFIED_STATIONS = PROJECT_DIR / "data" / "verified_stations.tsv"
STATION_COLUMNS = ("name", "reading", "operator", "location", "source_url")
# Use a distinct range whose IDs remain exact when represented as JSON numbers.
STATION_ID_BASE = 1 << 52
STATION_NAME_VARIANTS = str.maketrans({"髙": "高", "﨑": "崎", "ヶ": "ケ", "ヵ": "ケ"})
VARIATION_SELECTORS = re.compile(r"[\uFE00-\uFE0F\U000E0100-\U000E01EF]")
STATION_READING_PART = r"[ぁ-ゖゝゞー][ぁ-ゖゝゞー・ ]*"
STATION_READING = re.compile(
    rf"{STATION_READING_PART}(?:\({STATION_READING_PART}\)"
    rf"|<{STATION_READING_PART}>|〈{STATION_READING_PART}〉)?"
)
XML_LANGUAGE = "{http://www.w3.org/XML/1998/namespace}lang"
# The original export uses the midpoint of each JMdict priority range.
NAME_PRIORITIES = {"spec1": 658, "spec2": 2122}
READING_INFORMATION = {
    "ateji", "gikun", "io", "ik", "iK", "ok", "oK", "rk", "rK", "sk", "sK",
}


def open_xml(path):
    return gzip.open(path, "rb") if path.suffix.lower() == ".gz" else path.open("rb")


def read_entities(path):
    root = None
    entities = {}
    parser = expat.ParserCreate()

    def start_element(tag, attributes):
        nonlocal root
        if root is None:
            root = tag

    def entity_declaration(name, is_parameter, value, *unused):
        if not is_parameter and value is not None:
            entities[name] = value

    parser.StartElementHandler = start_element
    parser.EntityDeclHandler = entity_declaration
    with open_xml(path) as source:
        while root is None and (chunk := source.read(8192)):
            parser.Parse(chunk, False)
    if root != "JMnedict":
        raise ValueError("The names input must be a JMnedict XML file.")
    return entities


def values(element, tag):
    return [child.text for child in element.findall(tag) if child.text]


def required_text(element, tag):
    text = element.findtext(tag)
    if not text:
        raise ValueError(f"JMnedict element {element.tag} is missing {tag}.")
    return text


@dataclass(frozen=True)
class VerifiedStation:
    name: str
    reading: str
    operator: str
    location: str


def read_verified_stations(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.reader(source, delimiter="\t")
        if tuple(next(rows, ())) != STATION_COLUMNS:
            raise ValueError(f"Unexpected column names in {path}.")
        stations = []
        for line_number, row in enumerate(rows, start=2):
            if len(row) != len(STATION_COLUMNS):
                raise ValueError(f"Invalid station record in {path} on line {line_number}.")
            name, reading, operator, location, source_url = (value.strip() for value in row)
            url = urlsplit(source_url)
            if (
                not name
                or not operator
                or not STATION_READING.fullmatch(normalize("NFKC", reading))
                or url.scheme not in ("http", "https")
                or not url.hostname
            ):
                raise ValueError(f"Invalid station record in {path} on line {line_number}.")
            stations.append(VerifiedStation(name, reading, operator, location))
        return stations


def station_name_key(name):
    name = normalize("NFKC", name).translate(STATION_NAME_VARIANTS)
    name = "".join(VARIATION_SELECTORS.sub("", name).split())
    return name[:-1] if len(name) > 1 and name.endswith("駅") else name


def station_entry_id(name_key, reading):
    identity = f"{name_key}\0{reading}".encode("utf-8")
    hash_value = int.from_bytes(sha256(identity).digest()[:8], "big")
    return STATION_ID_BASE + (hash_value & (STATION_ID_BASE - 1))


class NameImporter:
    def __init__(self, database, entities):
        self.database = database
        self.entity_codes = {description: code for code, description in entities.items()}
        self.existing_ids = {row[0] for row in database.execute("SELECT id FROM vocab_entry")}
        self.source_ids = set()
        self.added = 0
        self.retained = 0
        self.rows = defaultdict(list)
        self.last_element_ids = {
            kind: database.execute(
                f"SELECT coalesce(max(element_id), 0) FROM vocab_{kind}_element"
            ).fetchone()[0]
            for kind in ("kanji", "kana")
        }
        self.last_sense_id = database.execute(
            "SELECT coalesce(max(id), 0) FROM vocab_sense"
        ).fetchone()[0]
        database.executemany(
            "INSERT OR IGNORE INTO vocab_entity (name, explanation) VALUES (?, ?)",
            entities.items(),
        )

    def add_form(self, entry_id, element, kind):
        prefix = "ke" if kind == "kanji" else "re"
        spelling = required_text(element, "keb" if kind == "kanji" else "reb")
        priorities = values(element, f"{prefix}_pri")
        rank = min((NAME_PRIORITIES[p] for p in priorities if p in NAME_PRIORITIES), default=None)
        no_kanji = kind == "kana" and element.find("re_nokanji") is not None
        element_id = self.add_spelling(entry_id, spelling, kind, rank, no_kanji)
        if kind == "kana":
            for restriction in values(element, "re_restr"):
                self.rows["vocab_kana_restriction"].append((element_id, restriction))
        for priority in priorities:
            self.rows[f"vocab_{kind}_priority"].append((element_id, priority))
        for information in values(element, f"{prefix}_inf"):
            code = self.entity_codes.get(information, information)
            if code not in READING_INFORMATION:
                raise ValueError(f"Unsupported reading information {information!r} on entry {entry_id}.")
            self.rows[f"vocab_{kind}_information"].append((element_id, code))

    def add_spelling(self, entry_id, spelling, kind, rank=None, no_kanji=False):
        self.last_element_ids[kind] += 1
        element_id = self.last_element_ids[kind]
        form_key = (element_id, entry_id, spelling)
        row = (*form_key, int(no_kanji), rank) if kind == "kana" else (*form_key, rank)
        self.rows[f"vocab_{kind}_element"].append(row)
        return element_id

    def new_sense(self, entry_id):
        self.last_sense_id += 1
        sense_id = self.last_sense_id
        self.rows["vocab_sense"].append((sense_id, entry_id))
        return sense_id

    def add_sense(self, entry_id, translation):
        sense_id = self.new_sense(entry_id)
        for category in values(translation, "name_type"):
            self.rows["vocab_sense_miscellaneous"].append(
                (sense_id, self.entity_codes.get(category, category))
            )
        for reference in values(translation, "xref"):
            self.rows["vocab_sense_cross_reference"].append((sense_id, reference))
        for gloss in translation.findall("trans_det"):
            if gloss.text:
                self.rows["vocab_sense_gloss"].append(
                    (sense_id, gloss.text, gloss.get(XML_LANGUAGE), None)
                )

    def add_entry(self, entry):
        entry_id = int(required_text(entry, "ent_seq"))
        if entry_id in self.source_ids:
            raise ValueError(f"JMnedict contains entry {entry_id} more than once.")
        self.source_ids.add(entry_id)
        if entry_id in self.existing_ids:
            self.retained += 1
            return

        readings = entry.findall("r_ele")
        translations = entry.findall("trans")
        if not readings or not translations:
            raise ValueError(f"JMnedict entry {entry_id} is missing a reading or translation.")

        self.rows["vocab_entry"].append((entry_id,))
        self.rows["jmnedict_entry"].append((entry_id,))
        for element in entry.findall("k_ele"):
            self.add_form(entry_id, element, "kanji")
        for element in readings:
            self.add_form(entry_id, element, "kana")
        for translation in translations:
            self.add_sense(entry_id, translation)
        self.added += 1

        if self.added % BATCH_SIZE == 0:
            self.write_rows()

    def add_verified_stations(self, stations):
        if not stations:
            return 0

        candidate_names = {station_name_key(station.name) for station in stations}
        existing_names = set()
        for (spelling,) in self.database.execute("""
            SELECT reading FROM vocab_kanji_element
            UNION ALL
            SELECT reading FROM vocab_kana_element
        """):
            key = station_name_key(spelling)
            if key in candidate_names:
                existing_names.add(key)

        identities = set()
        station_ids = set()
        for station in stations:
            key = station_name_key(station.name)
            identity = (key, station.reading)
            if key in existing_names or identity in identities:
                continue
            entry_id = station_entry_id(*identity)
            if entry_id in station_ids or entry_id in self.existing_ids or entry_id in self.source_ids:
                raise ValueError(f"Dictionary entry ID collision for {station.name}.")
            identities.add(identity)
            station_ids.add(entry_id)
            self.rows["vocab_entry"].append((entry_id,))
            self.rows["additional_station_entry"].append((entry_id,))
            self.add_spelling(entry_id, station.name, "kanji")
            self.add_spelling(entry_id, station.reading, "kana")
            sense_id = self.new_sense(entry_id)
            self.rows["vocab_sense_miscellaneous"].append((sense_id, "station"))
            gloss = "railway station"
            if station.location:
                gloss += f" in {station.location}"
            gloss += f" ({station.operator})"
            self.rows["vocab_sense_gloss"].append((sense_id, gloss, "eng", None))
        return len(station_ids)

    def write_rows(self):
        # Write parent rows first. Child tables already deduplicate identical tags and glosses.
        parents = ("vocab_entry", "vocab_kanji_element", "vocab_kana_element", "vocab_sense")
        tables = (*parents, *(name for name in self.rows if name not in parents))
        for table in tables:
            rows = self.rows[table]
            if rows:
                placeholders = ", ".join("?" for _ in rows[0])
                insert = "INSERT" if table in parents else "INSERT OR IGNORE"
                self.database.executemany(f"{insert} INTO {table} VALUES ({placeholders})", rows)
                rows.clear()


def build_database(base, names, output, stations_path=VERIFIED_STATIONS):
    base, names, output, stations_path = (path.resolve() for path in (base, names, output, stations_path))
    if output in (base, names, stations_path):
        raise ValueError("The output must be a different file from every input.")

    stations = read_verified_stations(stations_path)
    entities = read_entities(names)
    with TemporaryDirectory(dir=output.parent, prefix=".jmnedict-") as scratch:
        temporary_database = Path(scratch) / output.name
        with closing(sqlite3.connect(base.as_uri() + "?mode=ro", uri=True)) as original:
            if original.execute("PRAGMA user_version").fetchone()[0] != BASE_VERSION:
                raise ValueError(f"The base database must be version {BASE_VERSION}.")
            with closing(sqlite3.connect(temporary_database)) as database:
                original.backup(database)
                database.execute("PRAGMA foreign_keys = ON")
                database.execute("PRAGMA journal_mode = OFF")
                database.execute("""
                    CREATE TABLE jmnedict_entry (
                        entry_id INTEGER PRIMARY KEY REFERENCES vocab_entry(id) ON DELETE CASCADE
                    )
                """)
                database.execute("""
                    CREATE TABLE additional_station_entry (
                        entry_id INTEGER PRIMARY KEY REFERENCES vocab_entry(id) ON DELETE CASCADE
                    )
                """)
                importer = NameImporter(database, entities)
                with open_xml(names) as source:
                    events = ElementTree.iterparse(source, events=("start", "end"))
                    _, root = next(events)
                    for event, element in events:
                        if event == "end" and element.tag == "entry":
                            importer.add_entry(element)
                            root.remove(element)
                if not importer.source_ids:
                    raise ValueError("JMnedict contains no entries.")
                importer.write_rows()
                station_count = importer.add_verified_stations(stations)
                importer.write_rows()
                database.commit()
                for table in ("vocab_kanji_element", "vocab_kana_element", "vocab_sense"):
                    database.execute(f"CREATE INDEX IF NOT EXISTS {table}_entry_id ON {table}(entry_id)")
                database.execute(f"PRAGMA user_version = {DATABASE_VERSION}")
                database.commit()
                database.execute("VACUUM")
                if database.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("SQLite reported a problem with the generated database.")
                if database.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("The generated database contains an invalid reference.")
                total = database.execute("SELECT count(*) FROM vocab_entry").fetchone()[0]
                if total != len(importer.existing_ids) + importer.added + station_count:
                    raise ValueError("The generated database has an unexpected vocabulary count.")
                name_count = database.execute("SELECT count(*) FROM jmnedict_entry").fetchone()[0]
                if name_count != importer.added:
                    raise ValueError("The generated database has an unexpected JMnedict count.")
                stored_stations = database.execute("SELECT count(*) FROM additional_station_entry").fetchone()[0]
                if stored_stations != station_count:
                    raise ValueError("The generated database has an unexpected additional station count.")
        temporary_database.replace(output)

    print(f"Saved {output.name} with {total:,} entries.")
    print(f"Added {importer.added:,} JMnedict entries and kept {importer.retained:,} already in the base.")
    print(f"Added {station_count:,} verified station names.")


def main():
    parser = argparse.ArgumentParser(description="Add JMnedict and verified station names to the Kanji Dojo dictionary.")
    parser.add_argument("--base", type=Path, default=INPUT_DIR / f"kanji-dojo-data-base-v{BASE_VERSION}.sql")
    parser.add_argument("--names", type=Path, default=INPUT_DIR / "JMnedict-2026-12-03.xml.gz")
    parser.add_argument("--stations", type=Path, default=VERIFIED_STATIONS)
    parser.add_argument("--output", type=Path, default=PROJECT_DIR / f"kanji-dojo-data-base-v{DATABASE_VERSION}.sql")
    arguments = parser.parse_args()
    build_database(arguments.base, arguments.names, arguments.output, arguments.stations)


if __name__ == "__main__":
    main()
