from unittest.mock import Mock

import pytest

from ClipAI.core.errors import InputError
from ClipAI.core.models import ImageContent
from ClipAI.services.input_resolver import InputResolver


@pytest.mark.parametrize("before, after, reads", [(7, 7, 1), (9, 9, 0), (7, 9, 1), (0, 0, 0)])
def test_direct_ocr_only_reads_the_trigger_image(before, after, reads):
    clipboard = Mock()
    image = ImageContent(b"test image", "image/png")
    clipboard.read_image.return_value = image
    sequence = Mock(side_effect=[before, after])
    resolver = InputResolver(clipboard, clipboard_sequence=sequence)
    if before == after == 7:
        document = resolver.resolve_frozen_clipboard_image(7)
        assert document.source == "screenshot"
        assert document.image is image
    else:
        with pytest.raises(InputError):
            resolver.resolve_frozen_clipboard_image(7)
    assert clipboard.read_image.call_count == reads
    assert not clipboard.read_text.called
