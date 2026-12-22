"""Pure applicability checks over the caller's locked evidence snapshot."""

from uuid import UUID

from app.services.product_catalog import normalize

KINDS = {
    "specifications": {"product"},
    "price": {"product"},
    "comparison": {"product"},
    "warranty": {"warranty"},
    "returns": {"returns"},
    "delivery": {"delivery"},
    "care": {"care", "instructions"},
    "cooking": {"cooking"},
}
COMPATIBILITY = {"induction_required", "dishwasher_required"}


class DecisionContext:
    """Never built from result JSON; no queries or locks after the batch clock."""

    def __init__(self, state, batch):
        if not isinstance(state, dict):
            raise TypeError("Discovery context required")
        self.state, self.batch = state, batch
        self.information = state["requested_information"]
        self.requested_predicates = state.get("requested_predicates")
        self.requirements = (
            set(state["preferences"].get("constraints", {}).get("value", []))
            & COMPATIBILITY
        )
        self.variants = [UUID(v) for v in state["comparison_variants"]] or (
            [UUID(state["selected_variant_id"])] if state["selected_variant_id"] else []
        )
        if self.information != "cooking" and not self.variants:
            raise ValueError("Resolved product required")
        if self.information == "comparison" and len(self.variants) != 2:
            raise ValueError("Two comparison subjects required")
        if state["intent"] in {
            "complaint",
            "sensitive",
            "unsupported",
            "availability",
            "order",
            "refund",
        } or "damaged_coating" in state["preferences"].get("constraints", {}).get(
            "value", []
        ):
            raise ValueError("Handoff required")
        self.products, self.categories, self.subjects = set(), set(), set()
        for identifier in self.variants:
            v = batch.variants[identifier]
            p = batch.products[v.product_id]
            size = state["preferences"].get("size", {}).get("value")
            coating = state["preferences"].get("coating", {}).get("value")
            if (
                identifier not in batch.valid_variants
                or v.market != state["market"]
                or (size is not None and float(v.size_cm) != float(size))
                or (coating is not None and normalize(v.coating) != normalize(coating))
            ):
                raise ValueError("Inapplicable product")
            self.products.add(p.id)
            self.categories.add(p.category_id)
            self.subjects.add(v.sku)
            if state["selected_variant_id"] and (
                str(p.id) != state["selected_product_id"]
                or str(p.id) != state["product_family_id"]
                or (str(p.category_id) if p.category_id else None)
                != state["category_id"]
            ):
                raise ValueError("Inconsistent selection")

    def applicable(self, revision):
        kinds = KINDS.get(self.information, {"product"})
        if self.requirements:
            kinds = kinds | {"product", "instructions"}
        if (
            revision.market != self.state["market"]
            or revision.language not in {self.state["response_language"], "en"}
            or revision.kind not in kinds
        ):
            return False
        if self.information == "cooking":
            return revision.kind == "cooking" and not any(
                (revision.variant_id, revision.product_id, revision.category_id)
            )
        return (
            (revision.variant_id is None or revision.variant_id in self.variants)
            and (revision.product_id is None or revision.product_id in self.products)
            and (
                revision.category_id is None or revision.category_id in self.categories
            )
        )

    def fact_subject(self, revision, fact):
        expected = (
            self.batch.variants[revision.variant_id].sku
            if revision.variant_id
            else self.batch.products[revision.product_id].sku
            if revision.product_id
            else "general"
        )
        return fact["subject"] == expected
