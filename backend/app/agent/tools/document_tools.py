"""
Phase 2 Read-Only Document, KYC & Legal Record Tools for Kshetra Agent.

Schema Truthfulness Note:
The current Kshetra SQLAlchemy schema does NOT contain a `documents` or `customer_documents`
table or a required-document checklist. These tools surface the actual database-backed KYC
and legal/layout records (`CrmCustomer.pan`, `CrmCustomer.aadhar`, `CrmCustomer.agreement_status`,
`ProjectLegal`, `LayoutSource`) and transparently report the `documentsTableAvailable: false` gap.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool, tool
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.agent.tools.tool_utils import (
    init_artifact_bucket,
    record_sources,
    record_warnings,
    run_authorized_tool,
)
from app.services.erp_intelligence_service import erp_intelligence_service_instance


class GetCustomerDocumentsInput(BaseModel):
    customer_identifier: str = Field(
        ...,
        min_length=1,
        description="Customer ID or name to inspect KYC & agreement document status.",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional authorized project UUID or name filter.",
    )


class GetProjectLegalAndLayoutDocsInput(BaseModel):
    project_identifier: str = Field(
        ...,
        min_length=1,
        description="Authorized project UUID or name.",
    )


def build_document_tools(
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Optional[Dict[str, Any]] = None,
    db_lock: Optional[threading.RLock] = None,
) -> List[BaseTool]:
    artifacts = init_artifact_bucket(collected_artifacts)
    lock = db_lock or threading.RLock()

    @tool(args_schema=GetCustomerDocumentsInput)
    def get_customer_documents(
        customer_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> str:
        """
        Retrieve database-backed KYC (masked PAN/Aadhaar provided vs pending), agreement status,
        and related project legal/layout records for a customer. Reports schema gap transparently
        since no backend customer_documents table exists yet.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_customer_documents(
                db=db,
                authorized_ids=authorized_ids,
                customer_identifier=customer_identifier,
                project_identifier=project_identifier,
            )
            if not res.get("error"):
                if res.get("schemaGap"):
                    record_warnings(artifacts, [res["schemaGap"]])
                artifacts["documents"].append({
                    "customer": res.get("customer"),
                    "kycAndAgreementStatus": res.get("kycAndAgreementStatus"),
                    "documentsTableAvailable": False,
                })
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_customer_documents", fn=_run
        )

    @tool(args_schema=GetProjectLegalAndLayoutDocsInput)
    def get_project_legal_and_layout_docs(project_identifier: str) -> str:
        """
        Retrieve RERA registration, approving authority, and uploaded layout blueprint source
        metadata (`project_legal` & `layout_sources`) for an authorized project.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_project_legal_and_layout_docs(
                db=db,
                authorized_ids=authorized_ids,
                project_identifier=project_identifier,
            )
            if not res.get("error"):
                if res.get("schemaGap"):
                    record_warnings(artifacts, [res["schemaGap"]])
                if res.get("projectLegalAndLayout"):
                    artifacts["documents"].append(res["projectLegalAndLayout"])
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db,
            db_lock=lock,
            auth_context=auth_context,
            tool_name="get_project_legal_and_layout_docs",
            fn=_run,
        )

    return [get_customer_documents, get_project_legal_and_layout_docs]
