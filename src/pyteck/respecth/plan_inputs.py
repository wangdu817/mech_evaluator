"""Capture input bytes once and prepare solver files in an isolated directory."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re

import yaml

from ..gas_io import _input_file
from .cases import prepare_mechanism


@dataclass(frozen=True)
class FrozenFile:
    path: str
    sha256: str
    payload: bytes

    @classmethod
    def read(cls, path):
        payload = Path(path).read_bytes()
        return cls(str(path), sha256(payload).hexdigest(), payload)

    def descriptor(self):
        return {"path": self.path, "sha256": self.sha256, "size": len(self.payload)}


@dataclass(frozen=True)
class Reference:
    source: str
    filename: str
    section: str
    destination: str
    start: int
    end: int


def _yaml_references(blob):
    root = yaml.compose(blob.payload.decode("utf-8-sig"), Loader=yaml.BaseLoader)
    seen = set()

    def walk(node, reference_context=False, phase_context=False):
        visit = (id(node), reference_context, phase_context)
        if visit in seen:
            return
        seen.add(visit)
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                walk(key, reference_context, phase_context)
                name = key.value if isinstance(key, yaml.ScalarNode) else ""
                walk(value, reference_context or (phase_context and name in
                     {"species", "reactions", "elements", "adjacent-phases"}),
                     phase_context or name == "phases")
        elif isinstance(node, yaml.SequenceNode):
            for value in node.value:
                walk(value, reference_context, phase_context)
        elif isinstance(node, yaml.ScalarNode):
            # All documented section imports in phase definitions, and explicit
            # YAML filenames in other Cantera sections such as phase references.
            if "/" in node.value and (reference_context or re.fullmatch(r".+\.ya?ml/[^/\s]+", node.value)):
                filename, section = node.value.rsplit("/", 1)
                if filename and section and "://" not in filename:
                    references[node.start_mark.index] = (node, filename, section)

    references = {}
    walk(root)
    return references.values()


def _resolve_reference(filename, source):
    parent = Path(source).parent
    candidate = parent / filename
    return str(candidate.resolve() if candidate.is_file() else _input_file(filename, parent))


@dataclass(frozen=True)
class FrozenInputs:
    files: tuple[FrozenFile, ...]
    references: tuple[Reference, ...]

    @classmethod
    def capture(cls, datasets, mechanisms):
        files, references, yaml_seen = {}, [], set()

        def capture(path):
            if path not in files:
                files[path] = FrozenFile.read(path)
            return files[path]

        def capture_yaml(path):
            if path in yaml_seen:
                return
            yaml_seen.add(path)
            for node, filename, section in _yaml_references(capture(path)):
                destination = _resolve_reference(filename, path)
                references.append(Reference(path, filename, section, destination,
                                            node.start_mark.index, node.end_mark.index))
                capture_yaml(destination)

        for path in datasets:
            capture(path)
        for entry in mechanisms:
            for key in ("path", "thermo", "transport"):
                if entry.get(key):
                    capture(entry[key])
            if Path(entry["path"]).suffix.lower() != ".inp":
                capture_yaml(entry["path"])
        return cls(tuple(files[key] for key in sorted(files)), tuple(sorted(
            references, key=lambda ref: (ref.source, ref.start))))

    def differences(self):
        differences = []
        for file in self.files:
            try:
                current = FrozenFile.read(file.path).sha256
            except OSError as error:
                differences.append({"field": "input", "path": file.path, "expected": file.sha256,
                                    "actual": None, "reason": type(error).__name__})
                continue
            if current != file.sha256:
                differences.append({"field": "input", "path": file.path, "expected": file.sha256, "actual": current})
        for ref in self.references:
            try:
                current = _resolve_reference(ref.filename, ref.source)
            except OSError:
                current = None
            if current != ref.destination:
                differences.append({"field": "input_reference", "path": ref.source, "reference": ref.filename,
                                    "expected": ref.destination, "actual": current})
        return differences


def _stage_mechanisms(snapshot, mechanisms, directory):
    by_path = {file.path: file for file in snapshot.files}
    yaml_paths = {entry["path"] for entry in mechanisms if Path(entry["path"]).suffix.lower() != ".inp"}
    yaml_paths.update(ref.destination for ref in snapshot.references)
    staged = {}

    def path_for(path):
        if path not in staged:
            suffix = ".yaml" if path in yaml_paths else Path(path).suffix
            staged[path] = directory / f"input-{len(staged)}{suffix}"
        return staged[path]

    refs = {}
    for ref in snapshot.references:
        refs.setdefault(ref.source, []).append(ref)
    copies = []
    for entry in mechanisms:
        options = dict(entry)
        inputs = {}
        for key in ("path", "thermo", "transport"):
            if options.get(key):
                original = by_path[options[key]]
                options[key] = str(path_for(original.path))
                inputs[key] = {"path": original.path, "sha256": original.sha256}
        reachable = set()
        pending = [entry["path"]]
        while pending:
            for ref in refs.get(pending.pop(), ()):
                if ref.destination not in reachable:
                    reachable.add(ref.destination)
                    pending.append(ref.destination)
        for i, path in enumerate(sorted(reachable)):
            inputs[f"yaml_dependency_{i}"] = {"path": path, "sha256": by_path[path].sha256}
            path_for(path)
        copies.append((options, inputs))

    for source, target in staged.items():
        blob = by_path[source].payload
        if source in refs:
            text = blob.decode("utf-8-sig")
            for ref in reversed(refs[source]):
                token = text[ref.start:ref.end]
                prefix = re.match(r"(?:&\S+\s+)?", token).group()
                replacement = json.dumps(f"{staged[ref.destination].name}/{ref.section}")
                text = text[:ref.start] + prefix + replacement + text[ref.end:]
            blob = text.encode("utf-8")
        target.write_bytes(blob)
    return copies


@contextmanager
def prepare_frozen(snapshot, mechanisms, config):
    from .workspace_identity import scratch_directory

    with scratch_directory(prefix="plan-", required_bytes=sum(len(file.payload) for file in snapshot.files)) as temp:
        directory = Path(temp)
        copies = _stage_mechanisms(snapshot, mechanisms, directory)
        prepared = []
        for options, inputs in copies:
            mechanism = prepare_mechanism({**options, "prepared_dir": str(directory / "prepared")},
                                          source_inputs=inputs)
            if config.solver["backend"] == "chemkin":
                from .backends.mechanism import prepare_chemkin_mechanism

                native_inputs = {k: {**v, "path": options.get(k, v["path"])} for k, v in inputs.items()}
                native = replace(mechanism, provenance={**mechanism.provenance, "inputs": native_inputs})
                mechanism = prepare_chemkin_mechanism(native, config.solver["chemkin"], directory / "prepared")
                mechanism = replace(mechanism, provenance={**mechanism.provenance, "inputs": inputs})
            prepared.append(mechanism)
        yield directory, prepared


def freeze_prepared(mechanism, directory, artifacts):
    """Replace disposable preparation paths with relocatable artifact references."""
    def relative(path):
        source = Path(path)
        name = source.relative_to(directory).as_posix()
        if name not in artifacts:
            artifacts[name] = FrozenFile.read(source)
            artifacts[name] = replace(artifacts[name], path=name)
        return name

    provenance = dict(mechanism.provenance)
    native = provenance.get("backend_inputs", {}).get("chemkin")
    if native:
        native = dict(native)
        for key in ("chem", "therm", "tran"):
            if key in native:
                native[key] = {**native[key], "path": relative(native[key]["path"])}
        # Preprocessor scratch/log paths are diagnostic, never execution inputs.
        for key in ("summaryfile", "conversion_log"):
            native.pop(key, None)
        provenance["backend_inputs"] = {"chemkin": native}
    return replace(mechanism, path=relative(mechanism.path), provenance=provenance)
