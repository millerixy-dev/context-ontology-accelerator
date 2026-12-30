-- pc_insurance subset DDL for the vs-jdbc-source-local acceptance PostgreSQL
-- (deploy/macos/vs-onto-engine-local/compose.yaml service jdbc-postgres).
--
-- Tables and columns mirror packages/tests/fixtures/data-catalog/sample_data/
-- pc_insurance.json (db "pc_insurance"). The fixture's 12-table graph has
-- foreign keys into tables outside any self-contained subset (Catastrophe,
-- Insurable_Object, Occurrence, Claim_Offer, Coverage, ...); those dangling
-- FKs are DROPPED here so the subset stays consistent. FKs kept:
--   Policy_Amount.Policy_Identifier        -> Policy
--   Premium.Policy_Amount_Identifier       -> Policy_Amount
--   Claim_Amount.Claim_Identifier          -> Claim
-- The fixture's Claim self-reference (PK -> PK) is not reproduced.
-- Runs once, on first init of the jdbc-pg-data volume.

CREATE TABLE "Policy" (
    "Policy_Identifier"             INTEGER NOT NULL,
    "Effective_Date"                TIMESTAMP,
    "Expiration_Date"               TIMESTAMP,
    "Policy_Number"                 VARCHAR(64),
    "Status_Code"                   VARCHAR(16),
    "Geographic_Location_Identifier" INTEGER,
    CONSTRAINT pk_policy PRIMARY KEY ("Policy_Identifier")
);

CREATE TABLE "Claim" (
    "Claim_Identifier"                   INTEGER NOT NULL,
    "Catastrophe_Identifier"             INTEGER,
    "Claim_Description"                  VARCHAR(256),
    "Claims_Made_Date"                   TIMESTAMP,
    "Company_Claim_Number"               VARCHAR(64),
    "Company_Subclaim_Number"            VARCHAR(64),
    "Insurable_Object_Identifier"        INTEGER,
    "Occurrence_Identifier"              INTEGER,
    "Entry_Into_Claims_Made_Program_Date" TIMESTAMP,
    "Claim_Open_Date"                    TIMESTAMP,
    "Claim_Close_Date"                   TIMESTAMP,
    "Claim_Reopen_Date"                  TIMESTAMP,
    "Claim_Status_Code"                  VARCHAR(16),
    "Claim_Reported_Date"                TIMESTAMP,
    CONSTRAINT pk_claim PRIMARY KEY ("Claim_Identifier")
);

CREATE TABLE "Claim_Amount" (
    "Claim_Amount_Identifier"  BIGINT NOT NULL,
    "Claim_Identifier"         INTEGER NOT NULL,
    "Claim_Offer_Identifier"   INTEGER,
    "Amount_Type_Code"         VARCHAR(16),
    "Event_Date"               TIMESTAMP,
    "Claim_Amount"             NUMERIC(12, 2),
    "Insurance_Type_Code"      CHAR(8),
    CONSTRAINT pk_claim_amount PRIMARY KEY ("Claim_Amount_Identifier"),
    CONSTRAINT fk_claim_amount_claim FOREIGN KEY ("Claim_Identifier") REFERENCES "Claim" ("Claim_Identifier")
);

CREATE TABLE "Policy_Amount" (
    "Policy_Amount_Identifier"          BIGINT NOT NULL,
    "Geographic_Location_Identifier"    INTEGER NOT NULL,
    "Policy_Identifier"                 INTEGER,
    "Effective_Date"                    TIMESTAMP,
    "Amount_Type_Code"                  VARCHAR(16),
    "Earning_Begin_Date"                TIMESTAMP,
    "Earning_End_Date"                  TIMESTAMP,
    "Policy_Coverage_Detail_Identifier" INTEGER,
    "Policy_Amount"                     NUMERIC(12, 2),
    "Insurable_Object_Identifier"       INTEGER,
    "Insurance_Type_Code"               CHAR(8),
    CONSTRAINT pk_policy_amount PRIMARY KEY ("Policy_Amount_Identifier"),
    CONSTRAINT fk_policy_amount_policy FOREIGN KEY ("Policy_Identifier") REFERENCES "Policy" ("Policy_Identifier")
);

CREATE TABLE "Premium" (
    "Policy_Amount_Identifier" BIGINT NOT NULL,
    CONSTRAINT pk_premium PRIMARY KEY ("Policy_Amount_Identifier"),
    CONSTRAINT fk_premium_policy_amount FOREIGN KEY ("Policy_Amount_Identifier") REFERENCES "Policy_Amount" ("Policy_Amount_Identifier")
);
