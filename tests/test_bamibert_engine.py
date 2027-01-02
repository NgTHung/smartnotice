import pytest

pytest.importorskip("numpy")

import numpy as np  # noqa: E402


def test_bamibert_fit_keeps_profile_and_reloads_predictions(tmp_path):
    torch = pytest.importorskip("torch")
    tokenizer_lib = pytest.importorskip("tokenizers")
    transformers = pytest.importorskip("transformers")

    from smartnotice.modeling.bamibert_engine import BamiEngine

    tokens = ["<s>", "<pad>", "</s>", "<unk>", "<mask>", "event", "profile", "other"]
    vocabulary = dict(zip(tokens, range(len(tokens)), strict=True))
    tokenizer = tokenizer_lib.Tokenizer(
        tokenizer_lib.models.WordLevel(vocabulary, unk_token="<unk>")
    )
    tokenizer.pre_tokenizer = tokenizer_lib.pre_tokenizers.Whitespace()
    tokenizer.post_processor = tokenizer_lib.processors.RobertaProcessing(
        ("</s>", vocabulary["</s>"]), ("<s>", vocabulary["<s>"])
    )
    fast = transformers.PreTrainedTokenizerFast(
        tokenizer_object=tokenizer,
        bos_token="<s>",
        eos_token="</s>",
        cls_token="<s>",
        sep_token="</s>",
        unk_token="<unk>",
        pad_token="<pad>",
        mask_token="<mask>",
    )
    config = transformers.RobertaConfig(
        vocab_size=len(tokens),
        hidden_size=16,
        num_hidden_layers=2,
        num_attention_heads=2,
        intermediate_size=32,
        max_position_embeddings=32,
    )
    checkpoint = tmp_path / "base"
    transformers.RobertaForMaskedLM(config).save_pretrained(checkpoint, safe_serialization=True)
    fast.save_pretrained(checkpoint)

    engine = BamiEngine(checkpoint, max_length=16, batch_size=2, device="cpu")
    encoded = engine.encode(["event " * 30, "event", "other", "other event"], ["profile"] * 4)
    assert vocabulary["profile"] in encoded.input_ids[0].tolist()
    with pytest.raises(ValueError, match="profile"):
        engine.encode(["event"], ["profile " * 20])

    original_threads = torch.get_num_threads()
    torch.set_num_threads(1)
    try:
        model, recorded = engine.fit(
            encoded,
            np.array([0, 1, 2, 0]),
            np.array([0, 1, 2]),
            encoder_layers=1,
            learning_rate=1e-3,
            epochs=1,
            seed=42,
        )
        assert recorded["training_pairs"] == 3
        assert 0 < recorded["trainable_parameters"] < recorded["total_parameters"]
        assert all(
            not param.requires_grad for param in model.base_model.encoder.layer[0].parameters()
        )
        assert all(param.requires_grad for param in model.base_model.encoder.layer[1].parameters())
        order = np.array([1, 0, 3, 2])
        predictions = engine.predict(model, encoded, order)
        assert predictions.shape == (4, 3)
        np.testing.assert_allclose(predictions.sum(axis=1), 1, atol=1e-6)
        np.testing.assert_allclose(
            predictions, engine.predict(model, encoded, np.arange(4))[order], atol=1e-6
        )

        saved = tmp_path / "finetuned"
        engine.save(model, saved)
        assert (saved / "model.safetensors").is_file()
        restored = engine.load(saved)
        np.testing.assert_allclose(predictions, engine.predict(restored, encoded, order), atol=1e-6)
    finally:
        torch.set_num_threads(original_threads)
