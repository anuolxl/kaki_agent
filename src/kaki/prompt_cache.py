"""Deterministic request prefixes and an append-only send gate, independent of cache hits."""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict

from kaki.types import ProviderError


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def stable_tools(tools):
    # 只规范工具Schema；不排序协议项、数组、原生reasoning或工具参数字符串。
    return [json.loads(canonical(t)) for t in sorted(tools or [], key=lambda t: t["name"])]


class PrefixGuard:
    def __init__(self, namespace=""):
        self.namespace = namespace
        self.baselines = OrderedDict()
        self.headers = OrderedDict()

    def prepare(self, *, model, kind, scope, instructions, items, tools, boundary=None, strict=True):
        family = "main" if kind == "finalize" else kind
        header = fingerprint({"model": model, "tools": tools, "instructions": instructions})
        # 初始连续developer消息才是静态头；之后的任务上下文必须留在原始锚点。
        initial = []
        for item in items:
            if item.get("role") != "developer":
                break
            initial.append(item)
        static = fingerprint([header, initial[:1]])
        family_key = (family, model)
        known_static = self.headers.get(family_key)
        if (
            known_static
            and known_static != static
            and strict
            and boundary not in {"capability_change", "policy_change"}
        ):
            raise ProviderError("固定模型指令或工具Schema发生未声明变化，已阻止发送。", "prefix_drift")
        key = "kaki-v1-" + fingerprint([self.namespace, family, static])[:48]
        lane = (family, scope)
        previous = self.baselines.get(lane)
        hashes = tuple(fingerprint(x) for x in items)
        common = 0
        relation = "cold"
        if previous:
            old_header, old_hashes = previous
            for left, right in zip(old_hashes, hashes):
                if left != right:
                    break
                common += 1
            if old_header == header and common == len(old_hashes):
                relation = "identical" if len(hashes) == len(old_hashes) else "append"
            else:
                if not boundary and strict:
                    raise ProviderError(
                        "模型请求前缀发生未声明变化，已阻止发送；请检查上下文投影和工具清单。",
                        "prefix_drift",
                    )
                relation = "reset"
        metadata = {
            "version": 1,
            "family": family,
            "static_hash": static,
            "tools_hash": fingerprint(tools),
            "cache_key": key,
            "relation": relation,
            "shared_input_items": common,
            "input_items": len(items),
            "boundary": boundary if relation == "reset" else None,
        }
        return key, metadata, (lane, header, hashes, family_key, static)

    def commit(self, prepared):
        lane, header, hashes, family_key, static = prepared
        self.headers[family_key] = static
        self.headers.move_to_end(family_key)
        while len(self.headers) > 64:
            self.headers.popitem(last=False)
        self.baselines[lane] = (header, hashes)
        self.baselines.move_to_end(lane)
        while len(self.baselines) > 64:
            self.baselines.popitem(last=False)
