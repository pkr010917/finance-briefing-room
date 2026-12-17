"""공개 JSON은 읽을 때 구조를 검사하고 완성된 파일만 교체한다."""
import json
import os
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory


def read(path, kind):
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(obj, kind):
            raise ValueError
        return obj
    except (OSError, ValueError):
        raise RuntimeError(f"{path.name} 읽기 실패. 원본을 확인하세요.") from None


def publish(files):
    # 같은 디렉터리 안에서 교체해야 파일별로 원자적이다.
    # 여러 파일의 공개 단위는 daily가 성공한 뒤 만드는 Git 커밋이다.
    folder = next(iter(files)).parent
    with TemporaryDirectory(dir=folder) as scratch:
        staged, backups = {}, {}
        for path, obj in files.items():
            staged[path] = Path(scratch) / path.name
            payload = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            staged[path].write_text(payload, encoding="utf-8")
            if path.exists():
                backup = Path(scratch) / (path.name + ".previous")
                backup.write_bytes(path.read_bytes())
                backups[path] = backup

        replaced = []
        try:
            for path, temp in staged.items():
                os.replace(temp, path)
                replaced.append(path)
        except OSError:
            for path in reversed(replaced):
                if path in backups:
                    os.replace(backups[path], path)
                else:
                    path.unlink(missing_ok=True)
            raise


def strings(values):
    return isinstance(values, list) and all(isinstance(x, str) and x.strip() for x in values)


def valid_day(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def load_records(folder):
    history = read(folder / "history.json", list)
    columns = read(folder / "columns.json", list)
    trends = read(folder / "trends.json", dict)
    archive = read(folder / "events.json", dict)
    previous = read(folder / "briefing.json", dict)
    try:
        if not strings(columns) or not all(strings(h["topics"]) and datetime.fromisoformat(h["date"])
                                           for h in history):
            raise ValueError
        if not isinstance(trends["trends"], list) or not trends["trends"]:
            raise ValueError
        titles = [t["title"] for t in trends["trends"]]
        if not strings(titles) or len(set(titles)) != len(titles) or not all(
                strings([t["category"], t["desc"]]) for t in trends["trends"]):
            raise ValueError
        for bucket in [trends["unclassified"], *(t["articles"] for t in trends["trends"])]:
            if not isinstance(bucket, list) or not all(strings([a["title"], a["url"]]) for a in bucket):
                raise ValueError
        if previous["version"] != 1 or previous["status"] not in ("pending", "ok", "partial"):
            raise ValueError
        if previous["status"] != "pending" and not (valid_day(previous["date"]) and
                strings([previous[k] for k in ("question", "summary", "background", "analysis",
                                              "watch", "reflection", "answer")])
                and isinstance(previous["items"], list) and previous["reading"]
                and all(strings([a["title"], a["url"]]) for a in previous["reading"])):
            raise ValueError
        events = archive["events"]
        if archive["version"] != 1 or not isinstance(events, list):
            raise ValueError
        ids = set()
        for event in events:
            if (not strings([event["id"], event["fact"], event["trendId"], event["next"]])
                    or event["id"] in ids or event["status"] not in ("reported", "candidate", "corrected")
                    or not valid_day(event["recordedOn"]) or not event["sources"]
                    or not all(strings([a["title"], a["url"]]) for a in event["sources"])):
                raise ValueError
            ids.add(event["id"])
    except (TypeError, KeyError, ValueError):
        raise RuntimeError("저장된 운영 데이터 구조 오류. 발송과 저장을 중단합니다.") from None
    return history, columns, trends, archive, previous
