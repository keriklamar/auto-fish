import tempfile
import sys
from types import ModuleType
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "autodd"))
# The XML parser and geometry comparison do not need AutoDD's ML dependencies.
autodd = ModuleType("autodd")
autodd.digest = lambda path: ""
autodd.read_transcript = lambda path: (None, [])
sys.modules["autodd"] = autodd
from verify_premiere_ripple import compare, read_sequence


def write_sequence(path, duration, clips):
    root = ET.Element("xmeml")
    sequence = ET.SubElement(root, "sequence")
    rate = ET.SubElement(sequence, "rate")
    ET.SubElement(rate, "timebase").text = "25"
    ET.SubElement(rate, "ntsc").text = "FALSE"
    ET.SubElement(sequence, "duration").text = str(duration)
    media = ET.SubElement(sequence, "media")
    video = ET.SubElement(media, "video")
    track = ET.SubElement(video, "track")
    for clip_id, start, end, source_in, source_out in clips:
        item = ET.SubElement(track, "clipitem", id=clip_id)
        ET.SubElement(item, "start").text = str(start)
        ET.SubElement(item, "end").text = str(end)
        ET.SubElement(item, "in").text = str(source_in)
        ET.SubElement(item, "out").text = str(source_out)
        ET.SubElement(item, "sequence", id="sequence-13")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


class NestedSequenceXmlTests(unittest.TestCase):
    def test_read_and_compare_nested_sequence_across_ripple_export(self):
        with tempfile.TemporaryDirectory() as directory:
            before_path = Path(directory) / "source.xml"
            after_path = Path(directory) / "applied.xml"
            write_sequence(before_path, 100, [("clipitem-1", 0, 100, 0, 100)])
            write_sequence(after_path, 90, [
                ("clipitem-1", 0, 10, 0, 10),
                ("clipitem-2", 10, 90, 20, 100),
            ])

            before = read_sequence(before_path)
            after = read_sequence(after_path)

            self.assertEqual(before[3]["V1"][1][0].source, "nested-sequence:sequence-13")
            self.assertTrue(compare(before, after, [[10, 20]])["ripple_geometry_matches"])

    def test_reject_nested_sequence_without_stable_id(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.xml"
            write_sequence(path, 100, [("clipitem-1", 0, 100, 0, 100)])
            root = ET.parse(path).getroot()
            root.find(".//clipitem/sequence").attrib.pop("id")
            ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

            with self.assertRaisesRegex(ValueError, "nested sequence has no stable ID"):
                read_sequence(path)

    def test_still_rejects_media_clip_without_url(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.xml"
            write_sequence(path, 100, [("clipitem-1", 0, 100, 0, 100)])
            root = ET.parse(path).getroot()
            item = root.find(".//clipitem")
            item.remove(item.find("sequence"))
            ET.SubElement(item, "file", id="file-1")
            ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

            with self.assertRaisesRegex(ValueError, "source URL missing for clipitem-1"):
                read_sequence(path)


if __name__ == "__main__":
    unittest.main()
