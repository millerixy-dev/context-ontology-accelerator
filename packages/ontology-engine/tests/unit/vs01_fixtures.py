# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The four-graph VS01 sample ontologies: release A, release B and an invalid C.

Design "命名图与业务概念" fixes the sample domain: four ontologies, one named graph
each, all sharing the ``ex:`` business vocabulary so that a term's graph is
decided by its full IRI and never by its prefix.

===========  ==========================================  ==========================
ontology ID  named graph IRI                             declares
===========  ==========================================  ==========================
customer     ``https://coa.local/retail/customer``       ex:Customer, ex:placed
sales        ``https://coa.local/retail/sales``          ex:Order, ex:Line, ex:hasLine, ex:forProduct
product      ``https://coa.local/retail/product``        ex:Product, ex:suppliedBy
supplier     ``https://coa.local/retail/supplier``       ex:Supplier
===========  ==========================================  ==========================

``ex:placed`` is declared by the **customer** graph but its range is ``ex:Order``,
which the **sales** graph declares. That cross-graph reference is the case the
release-time term validation has to accept, and the same shape with the target
removed is what an invalid release must reject.

Release A is four v1 revisions. Release B keeps three of them and adds sales v2,
which drops a test annotation and adds a class with a property. Release C is the
invalid candidate: it removes the ``ex:Order`` declaration while ``ex:placed``
still points at it.
"""

from __future__ import annotations

EX = "https://example.org/sales#"

#: The four ontology IDs of the sample domain, in manifest order.
ONTOLOGY_IDS: tuple[str, ...] = ("customer", "sales", "product", "supplier")

#: The revision each ontology uses in release A.
RELEASE_A_REVISIONS: dict[str, str] = {"customer": "v1", "sales": "v1", "product": "v1", "supplier": "v1"}

#: Release B only moves the sales graph to v2; the other three keep v1.
RELEASE_B_REVISIONS: dict[str, str] = {"customer": "v1", "sales": "v2", "product": "v1", "supplier": "v1"}

_PREFIXES = """\
@prefix ex:   <https://example.org/sales#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdf:  <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .

"""

CUSTOMER_V1 = (
    _PREFIXES
    + """\
<https://coa.local/retail/customer> a owl:Ontology .

ex:Customer a owl:Class ;
    rdfs:label "Customer"@en .

# Declared here, but its range is declared by the sales graph.
ex:placed a owl:ObjectProperty ;
    rdfs:label "placed"@en ;
    rdfs:domain ex:Customer ;
    rdfs:range ex:Order .

ex:customerId a owl:DatatypeProperty ;
    rdfs:label "customerId"@en ;
    rdfs:domain ex:Customer ;
    rdfs:range xsd:string .
"""
)

_ORDER_FACT_PROPERTIES = """
ex:amount a owl:DatatypeProperty ; rdfs:domain ex:Order ; rdfs:range xsd:integer .
ex:orderDate a owl:DatatypeProperty ; rdfs:domain ex:Order ; rdfs:range xsd:date .
ex:lineOrderId a owl:DatatypeProperty ; rdfs:domain ex:Line ; rdfs:range xsd:string .
ex:lineNo a owl:DatatypeProperty ; rdfs:domain ex:Line ; rdfs:range xsd:integer .
"""

SALES_V1 = (
    _PREFIXES
    + """\
<https://coa.local/retail/sales> a owl:Ontology .

ex:Order a owl:Class ;
    rdfs:label "SalesOrder"@en .

ex:Line a owl:Class ;
    rdfs:label "OrderLine"@en .

ex:hasLine a owl:ObjectProperty ;
    rdfs:label "hasLine"@en ;
    rdfs:domain ex:Order ;
    rdfs:range ex:Line .

# Range is declared by the product graph.
ex:forProduct a owl:ObjectProperty ;
    rdfs:label "forProduct"@en ;
    rdfs:domain ex:Line ;
    rdfs:range ex:Product .

ex:orderId a owl:DatatypeProperty ;
    rdfs:label "orderId"@en ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .

ex:status a owl:DatatypeProperty ;
    rdfs:label "status"@en ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .

# Annotation present in A only. Release B removes it.
ex:Order rdfs:comment "VS01 fixture annotation, removed in v2"@en .
"""
    + _ORDER_FACT_PROPERTIES
)

# v2 drops the test annotation and adds a class carrying a property.
SALES_V2 = (
    _PREFIXES
    + """\
<https://coa.local/retail/sales> a owl:Ontology .

ex:Order a owl:Class ;
    rdfs:label "SalesOrder"@en .

ex:Line a owl:Class ;
    rdfs:label "OrderLine"@en .

ex:hasLine a owl:ObjectProperty ;
    rdfs:label "hasLine"@en ;
    rdfs:domain ex:Order ;
    rdfs:range ex:Line .

ex:forProduct a owl:ObjectProperty ;
    rdfs:label "forProduct"@en ;
    rdfs:domain ex:Line ;
    rdfs:range ex:Product .

ex:orderId a owl:DatatypeProperty ;
    rdfs:label "orderId"@en ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .

ex:status a owl:DatatypeProperty ;
    rdfs:label "status"@en ;
    rdfs:domain ex:Order ;
    rdfs:range xsd:string .

# Added in v2: the class and property the B-vs-A discovery comparison looks for.
ex:Return a owl:Class ;
    rdfs:label "Return"@en .

ex:returnReason a owl:DatatypeProperty ;
    rdfs:label "returnReason"@en ;
    rdfs:domain ex:Return ;
    rdfs:range xsd:string .
"""
    + _ORDER_FACT_PROPERTIES
)

PRODUCT_V1 = (
    _PREFIXES
    + """\
<https://coa.local/retail/product> a owl:Ontology .

ex:Product a owl:Class ;
    rdfs:label "Product"@en .

# Range is declared by the supplier graph.
ex:suppliedBy a owl:ObjectProperty ;
    rdfs:label "suppliedBy"@en ;
    rdfs:domain ex:Product ;
    rdfs:range ex:Supplier .

ex:productId a owl:DatatypeProperty ;
    rdfs:label "productId"@en ;
    rdfs:domain ex:Product ;
    rdfs:range xsd:string .
"""
)

SUPPLIER_V1 = (
    _PREFIXES
    + """\
<https://coa.local/retail/supplier> a owl:Ontology .

ex:Supplier a owl:Class ;
    rdfs:label "Supplier"@en .

ex:supplierId a owl:DatatypeProperty ;
    rdfs:label "supplierId"@en ;
    rdfs:domain ex:Supplier ;
    rdfs:range xsd:string .
"""
)

#: Release A: every ontology at v1.
RELEASE_A_SOURCES: dict[str, str] = {
    "customer": CUSTOMER_V1,
    "sales": SALES_V1,
    "product": PRODUCT_V1,
    "supplier": SUPPLIER_V1,
}

#: Release B: only the sales graph moves to v2.
RELEASE_B_SOURCES: dict[str, str] = {
    "customer": CUSTOMER_V1,
    "sales": SALES_V2,
    "product": PRODUCT_V1,
    "supplier": SUPPLIER_V1,
}

# The invalid candidate C: the sales graph no longer declares ex:Order, but the
# customer graph's ex:placed still points at it. Term validation must reject this
# as a missing target before anything is published.
SALES_INVALID_C = (
    _PREFIXES
    + """\
<https://coa.local/retail/sales> a owl:Ontology .

ex:Line a owl:Class ;
    rdfs:label "OrderLine"@en .

ex:forProduct a owl:ObjectProperty ;
    rdfs:label "forProduct"@en ;
    rdfs:domain ex:Line ;
    rdfs:range ex:Product .
"""
)

#: The invalid candidate C: sales graph with the ex:Order declaration removed.
RELEASE_C_SOURCES: dict[str, str] = {
    "customer": CUSTOMER_V1,
    "sales": SALES_INVALID_C,
    "product": PRODUCT_V1,
    "supplier": SUPPLIER_V1,
}

__all__ = [
    "CUSTOMER_V1",
    "EX",
    "ONTOLOGY_IDS",
    "PRODUCT_V1",
    "RELEASE_A_REVISIONS",
    "RELEASE_A_SOURCES",
    "RELEASE_B_REVISIONS",
    "RELEASE_B_SOURCES",
    "RELEASE_C_SOURCES",
    "SALES_INVALID_C",
    "SALES_V1",
    "SALES_V2",
    "SUPPLIER_V1",
]
